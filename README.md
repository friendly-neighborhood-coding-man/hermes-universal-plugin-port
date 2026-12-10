# Hermes Universal Port

**Port Claude and Cowork skills to Hermes, or try skills-only staging for Codex and Antigravity.**

Copied a Claude or Cowork skill only to find its slash command missing or get `Path traversal ('..') is not allowed` when it opens a referenced file? UVP inspects the skill, shows what won't carry over, and lets you review supported adaptations before installing.

## Install UVP 0.9.0

The one-command install is **not public yet**. The 0.9.0 release candidate is a local build. The review handoff records the exact commit and native install results from a disposable Hermes 1.0.0 home. The public GitHub URL below has **not** been tested, because nothing is published yet. A scanner verdict is not a release approval.

The command, once the release commit is public, is:

```sh
hermes plugins install https://github.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port.git --ref <full 40-character release commit SHA>
```

A commit cannot name its own SHA, so the exact value is published with the release notes and recorded in the final review handoff. Use the full SHA, not a branch name.

After a successful install, Hermes can prompt to enable UVP in an interactive terminal. If you left it disabled, run `hermes plugins enable universal-plugin-port --no-allow-tool-override`. Open a new local Hermes session and run `/universal-port help`. Installing UVP and opening its help do not require a separate UVP API key or call a model.

The command installs UVP itself, not an imported skill. It pins the **0.9.0 code build** and uses Hermes's custom Git install route, not a catalog-reviewed pin. If Hermes blocks installation, stop and read its findings; do not bypass the scanner. The [catalog entry](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/universal-plugin-port.yaml) can still point to an older version.

**First check, no model call:** `/universal-port help` was verified in Hermes 1.0.0's classic CLI after the install above. `/universal-port probe-local <absolute path to a local skill package>` is meant to show what can carry over, but in that test the classic CLI answered `BLOCKED: A local Hermes CLI or TUI operator session is required`: this is a known open issue in this release candidate, and the TUI was not tested. On the same Hermes 1.0.0 classic gateway route, the GitHub URL shortcut, `install <run_id> --confirm`, `resume` and `inspect-openclaw` keep their existing local-surface requirement and are unavailable. This does not affect the native `hermes plugins install` command. Already used `hermes import-agent`? See [Migration Doctor](#migration-doctor-fix-a-broken-document-link-after-hermes-import-agent). For the full Claude/Cowork staging and review flow, see the [guided workflow](#quickstart-guided-disposable-inspect--adapt--approve--install--verify--undo).

> UVP is an independent community project, not an official Hermes, Nous Research or Anthropic component. A disposable Hermes home is **not** an OS sandbox.

## Essential (0.9.0): read-only review of a Skill folder before you install it

Essential shows what in a local Skill folder deserves a look before installation: file and line, the text it found, a severity, and the web addresses the files mention. It installs nothing, runs none of the skill's code, fetches no URL, calls no model and does not change Hermes. It is a command you run yourself, separate from installation.

**Default path (stock Hermes scanner only).** Point it at a separate Hermes source checkout that you trust (the folder that holds `tools/skills_guard.py`) and the skill folder. Essential refuses a Hermes folder that is the skill folder or inside it, also through a link or junction; that check does not prove the checkout is trustworthy.

```sh
python <UVP folder>/uvp_essential.py review <skill folder> --hermes-root <Hermes source folder> --no-skillspector
```

The report shows Hermes's own Skills Guard result and install decision unchanged, then UVP's notes in a separate list. Hermes scans a bounded copy of the folder: if any path was left out (a link or junction, an oversized or unreadable file), a warning directly above Hermes's verdict says that the verdict is for the copy, not for the original folder, and the review is `INCOMPLETE`. Without SkillSpector the review always ends `INCOMPLETE` (exit code 3), because that check did not run; Hermes's verdict and decision are still shown in full. Exit code 0 means the review completed; it does not mean installation was approved. The report says so under its status line, and the JSON report always carries `"authorizes_install": false`; read Hermes's decision, which applies to the copied snapshot. A web address is listed as "reference found"; Essential never says it was contacted. Essential needs Python 3.11 or later.

**Optional: NVIDIA SkillSpector.** Essential does not download or install it, and never looks for it on PATH or in the current folder. If you install SkillSpector 2.13.9 yourself (tag `v2.13.9`, commit `9af01233e8f77a83c230829787e243e56d5c24e7`), pass the absolute path of that executable with `--skillspector <absolute path>` instead of `--no-skillspector`; a relative path, a path that cannot be resolved, or one inside the skill folder (also through a link or junction) is refused with exit code 2 before anything starts. The same rule applies to `--hermes-python`. That check is about where the program is, not what it is: an executable outside the skill folder must still be one you trust. Essential runs it in static mode (`--no-llm`) on the same bytes. Essential provides no network isolation: run it in a network-disabled environment you control (for example `docker run --network none`). A probe file (`--egress-probe`), your declared setup (`--egress`) and proxy settings are all shown as unverified, operator-supplied information, and the network warning stays on.

**What INCOMPLETE means.** Exit code 3 and `Review status: INCOMPLETE` mean something was not checked: a scanner was missing, timed out, failed or gave invalid output, SkillSpector was not the pinned version or reported partial coverage, a file was skipped (link, size or count limit), or dependency files were found but their vulnerability check was limited or unknown. The report lists each gap. An incomplete review is never a clean scan, and a complete one with no findings still does not mean the skill is safe. Details: [docs/ESSENTIAL_0.9.0.md](docs/ESSENTIAL_0.9.0.md).

## Before and after: one tested package

The pinned target is Anthropic's Apache-2.0 `knowledge-work-plugins/product-management`. The check uses three of its Skills, the real Hermes v0.22.7 resolver and `skill_view`, and **no model calls** (evidence: [before, fresh home](docs/evidence/p6-14/before-verbatim-fresh-home-001.json), [after, the installed candidate](docs/evidence/p6-14/)):

| What the installed Skill text tells the user or model to do | Verbatim copy in Hermes | The adapted candidate UVP installs |
|---|---|---|
| Run its documented Usage command (`/write-spec ...`) | **Fails**: the token does not resolve in Hermes | Resolves as `/ported-product-management:write-spec`; the argument is delivered |
| Open its referenced resource `../../CONNECTORS.md` | **Fails**: `Path traversal ('..') is not allowed.` | Opens; the file states the connectors are **NOT connected** |

This holds for all three pilot Skills. Both failures are real Hermes behaviour, not simulated. Each adaptation is recorded with before and after SHA-256 in `ADAPTATION_MANIFEST.json`, and `original/` stays byte-identical.

**Codex or Antigravity?** [Skills-only staging](#preview-codex-and-antigravity-skills-only-staging) is a preview and is not included in the catalog's v0.6.0 build. It doesn't connect accounts or bring across MCP, hooks, or rules. Validate each staged package before installation.

## Details and safeguards

### Hermes tools and approval

- `port_probe` asks Hermes for permission before it reads a named directory or reports its metadata. `/universal-port probe-local <absolute path>` requires Hermes to report a CLI or TUI surface. A generic gateway session labeled local does not qualify (including the Hermes 1.0.0 classic CLI). The registered source tools reject network-share and device paths.
- `port_fetch` asks for fresh approval before it reads public GitHub. `port_stage` asks before reading local files, then asks again before staging the fingerprinted content. Partial staging approval lists unsupported components. The tools fail closed without an available choice surface. The [guided operator workflow](#quickstart-guided-disposable-inspect--adapt--approve--install--verify--undo) supports local sources. Registered tools use fixed output directories inside the active profile's plugin data.
- `/universal-port <GitHub URL>` and `resume <run_id>` require a local CLI or TUI and fresh approval disclosing network access and bounded model calls that can incur charges. Job status and cancellation are scoped to the active profile. `install <run_id> --confirm` is likewise local and copies a validated portable package without enabling it.
- `inspect-openclaw <run_id>` requires a local CLI or TUI and separate approval naming the repository, pinned commit, entry file and source fingerprint. Node executes from a verified copy of the source on the host without sandboxing. The installed environment, external dependencies, and host resources remain outside the source fingerprint. The probe and stage tools never execute foreign JavaScript. Foreign role previews and historical bridge evidence are read-only. Live delegation is excluded from this release.

### Profile settings and stored data

The Hermes arXiv slash command is disabled by default. To let it ask for approval in an attached local CLI or TUI, set `plugins.entries.universal-plugin-port.settings.arxiv_enabled` to the YAML boolean `true` in that profile's `config.yaml`. Each request still needs its exact digest and fresh Hermes approval. The former process-wide environment setting has no effect.

New domain preferences and arXiv receipts are stored under the active profile's `plugin-data/universal-plugin-port/uvp-data/` and `plugin-data/universal-plugin-port/uvp-evidence/`. If the new preferences file is absent, UVP reads existing preferences in `uvp-data/` and writes a new file only after an approved change. The original preferences and receipts remain at their original paths. UVP leaves existing receipts in place and does not import them into the new directory.

## Migration Doctor: fix a broken document link after `hermes import-agent`

Hermes's official `agent-importers` plugin copies each skill folder into `skills/claude-code-imports/` (or `codex-imports/`, `cursor-imports/`). A link in `SKILL.md` that points outside that folder, such as `../../GUIDE.md`, then fails in Hermes with `Path traversal ('..') is not allowed.` The Doctor finds such links and repairs them only with your approval of the exact bytes. Tested on Claude Code imports. The `codex` and `cursor` import folders are accepted but have not been run. It is separate from the Codex/Antigravity staging preview above, which does not use it.

Use a disposable Hermes home that holds an empty `.uvp-disposable` file and into which `hermes import-agent` has already written. Keep the original source checkout: the repair copies the missing document from it.

```sh
python uvp_repair.py doctor    --home <home> --work <new dir outside the home> --origin <skill>=<source dir>::<path/to/skill>
python uvp_repair.py plan      --work <work>
python uvp_repair.py candidate --work <work> --finding <ID marked DETERMINISTIC_REPAIR_AVAILABLE>
python uvp_repair.py apply     --work <work> --finding <ID> --approve-digest <candidate_digest>
#   then type APPLY <last 12 characters of the digest> at the prompt
python uvp_repair.py verify    --work <work>
python uvp_repair.py rollback  --work <work> --finding <ID>
```

- **doctor** runs a fresh process in the home's own Hermes runtime. It locates every imported skill and tries every local link, using only the skill-catalog and file-safety helpers the Hermes plugin guide documents as public. It checks inline links in `SKILL.md` only (reference-style links and other files are not scanned). A static scan runs alongside. Each problem gets a finding ID: `BROKEN_RELATIVE_RESOURCE`, `DECLARED_DEPENDENCIES_UNVERIFIED` or `HOST_ARGUMENT_TOKEN`.
- **plan** checks applicable deterministic repairs first. `RES-LOCAL-1` copies the linked document from the pinned source next to `SKILL.md`, with a change notice, and rewrite the link. The rule only copies `.md`, `.markdown` or `.txt` files of up to 256 KB that are plain files inside the pinned source; a link, junction or hard link anywhere on the way is `UNSUPPORTED`, and a file name that matches the secret-name checks needs your decision. `ARGS-INSTR-1` rewrites a narrow whole-input `$ARGUMENTS` prose pattern to refer to Hermes's appended instruction. `RES-ASSET-1` can restore a permitted static asset from a pinned upstream blob without changing its bytes; the Hermes install scan still applies. Unmatched findings are reported as `DEPENDENCY_ACTION_REQUIRED`, `INSUFFICIENT_EVIDENCE`, `REQUIRES_USER_DECISION` or `UNSUPPORTED`, never guessed.
- **candidate** builds the repaired skill in the work directory and prints the diff, the full text of every added file, and its digest. The installed skill is not touched.
- **apply** needs the candidate's digest and the typed confirmation in an interactive terminal. There is no flag that skips the prompt. It refuses a wrong digest, a candidate that changed after you reviewed it, a changed plan or target skill, a replayed approval, a home without the marker, and links, junctions or hard links. If the apply fails part-way, the original skill is put back and you can retry; if it cannot be put back, the Doctor says MANUAL INSPECTION REQUIRED. The backup, journal and one-time ledger stay in the work directory.
- **verify** reports `INSTALL_INTEGRITY`, `RUNTIME_VERIFICATION`, `FUNCTIONAL_COMPATIBILITY` and `REPAIR_VERIFICATION` separately. `INSTALL_INTEGRITY` is reported `NOT_VERIFIED` because the Doctor does not check the importer's own result, and it does not count toward the final gate. Any `FAIL` or `NOT_VERIFIED` in the other three makes the final gate `HOLD`. `REPAIR_VERIFICATION` passes only if every acceptance test for each applied repair ran and passed; a test that cannot run counts as failed. The set depends on the flow. A `RES-LOCAL-1` repair has seven: Hermes still locates the skill, the rewritten link opens, every other skill still resolves, only the planned files changed, the source document is unchanged, the journal says `COMMITTED` and the installed bytes are the approved candidate, and no `.uvp-*` leftover folder sits beside the skill. A compatibility proposal has its own six ([docs/COMPAT_PROPOSALS.md](docs/COMPAT_PROPOSALS.md)). A repair whose journal is not settled (for example the skill changed during apply) is always checked, and holds.
- **rollback** refuses if the skill changed after the repair, restores the backup, and compares every affected file with its bytes from before the repair. It only touches the skill folder and backup that the Doctor itself derived, never paths taken from an edited journal. It stages and checks the restore before swapping it in, so the verified backup is never modified. Only a completed rollback is recorded as successful; a failed one says whether running it again is safe or manual recovery is required. See the walkthrough for manual recovery and verification limits.

Tested on Hermes v0.23.6 with the official `agent-importers` plugin and two synthetic skills ([walkthrough](docs/MIGRATION_DOCTOR.md)). Hermes refused the imported link; after the approved repair Hermes's `skill_view` opened it; after rollback the skill was byte-identical to the import and the link failed again.

Limits: disposable homes only, and skills only. The Doctor does not install packages, connect MCP servers or accounts, run skill code, or call a model, so the repaired skill's behaviour is not verified. A token finding alone does not prove that a slash command works. The Doctor does not drive the importer for you.

## Experimental (0.8.0): in-session AI suggestions

When a deterministic repair cannot cover a measured compatibility failure, `/universal-port propose-fix` can ask the model already selected in your local Hermes session for a small document patch. The command needs a work directory, the skill name, and bound evidence of the failing check. Hermes owns sign-in and model selection; a call may incur charges. UVP checks and shows the diff. It does not apply or execute the proposal. Its text checks are not isolation or a guarantee that rewritten instructions are safe.

In one Hermes 1.0.0 development run at `5718764`, the model resolved the remaining `policy-lookup` argument issue: the same acceptance check went from 5/7 to 7/7 in a disposable copy. This checked how Hermes passes the input and resolves resources, not a live policy-search response. See the [frozen test](docs/ACCEPTANCE_SESSION1_0.8.0.md).

The repeated, whole-input pattern now has the deterministic rule `ARGS-INSTR-1`. It was checked on three supported cases and 11 unchanged controls on Hermes 1.0.0. It does not rewrite arbitrary placeholders or positional arguments. Empty-input behaviour was observed but preservation was not verified. See the [argument rule tests](docs/ACCEPTANCE_ARGS_INSTR_0.8.0.md).

The standalone fixture-only [compatibility proposal experiment](docs/COMPAT_PROPOSALS.md) is separate. This release does not claim general AI conversion of plugins or MCP servers, or automatic application of model-generated patches.

## Preview: Codex and Antigravity skills-only staging

UVP can stage the **Skills** of a local Codex or Antigravity plugin checkout as an inert Hermes skill plugin. Only `SKILL.md` folders are registered; every other component stays out. UVP itself never installs, enables or runs the result.

| Format | Manifest UVP reads | Skill folders |
|---|---|---|
| Codex (`--source-format codex`) | `.codex-plugin/plugin.json` | manifest `skills`, else `skills/` |
| Antigravity (`--source-format antigravity`) | `.antigravity-plugin/plugin.json`, else root `plugin.json` (`.gemini-plugin/` is not supported) | `skills/` plus the manifest's extra `skills` folders |

Never ported: MCP/OAuth servers (`.mcp.json`, `mcp.json`, `mcp_config.json` or a manifest `mcpServers` entry; names are listed, nothing is connected), hooks, rules, agents, commands, apps, LSP servers, workflows and any other source entry outside the staged skill folders. Non-document files inside a skill folder (scripts, YAML, binaries) are copied as untrusted files: Hermes can show them to the model, and UVP has not verified running them. Staging refuses links, junctions and hard links, paths that leave the source, a skill folder that is the source root, and credential-like files (`.netrc`, `token.json`, `secrets.*`, SSH keys, `*.pem` and similar). The catalog deny list (`.env`, `.env.*`, `auth.json`, `credentials.json`, `.npmrc`, `.pypirc`, `id_rsa`, any case) is skipped silently and never copied. Only plain documents and manifest metadata at the source root (for example `README.md`, `LICENSE`, `assets/logo.svg`, `.codex-plugin/plugin.json`) are left off the exclusion list. The `--commit` value is declared provenance only, not verified against the local bytes.

Supported operator sequence, on a disposable `HERMES_HOME` only:

1. **Stage and review the exclusions.** Use absolute paths for the checkout and the stage directory; a path through a link or junction, or one containing `..`, is refused. Run without `--allow-partial` first. The refusal lists everything that will not be ported.
   ```sh
   python port_cli.py stage-skills <local checkout> <stage dir> --source-format codex --commit <40-char sha> --approve
   python port_cli.py stage-skills <local checkout> <stage dir> --source-format codex --commit <40-char sha> --approve --allow-partial
   ```
   Read `<stage dir>/<name>/PORTING_REPORT.json` and `REVIEW_REQUIRED.md`. `<name>` is `ported-codex-<manifest name>` or `ported-antigravity-<manifest name>`.
2. **Validate with Hermes.** `hermes plugins validate <stage dir>/<name>` must report `ok`. If Hermes's security scan fails, the package is **staged, not installable**: do not install it, and do not bypass the scan.
3. **Install** through Hermes's user-plugin directory. The target must not exist yet:
   ```sh
   cp -R <stage dir>/<name> "$HERMES_HOME/plugins/<name>"
   # PowerShell: Copy-Item -Recurse <stage dir>\<name> "$env:HERMES_HOME\plugins\<name>"
   ```
4. **Enable** without granting tool overrides: `hermes plugins enable <name> --no-allow-tool-override`. Start a new Hermes process. Each skill is available as `/<name>:<skill>`.
5. **Remove**: `hermes plugins remove <name>` deletes the plugin directory and its `plugins.enabled` entry. Hermes keeps its own bookkeeping: an empty `plugins.entries`, `_config_version`, and the `skills/.usage.json` ledger.

This sequence has no UVP approval receipt, digest binding or undo journal; those exist only in the guided Claude/Cowork flow below. Skills-only compatibility means that the text is registered and resolves, and that arguments are delivered. It says nothing about model behaviour, full plugin parity or account integration.

## Quickstart (guided, disposable): Inspect → Adapt → Approve → Install → Verify → Undo

Requires Python 3.12+ (tested on 3.12 and 3.14) and the Hermes CLI on `PATH` (or `HERMES_EXE`). Each step is one command. Every step that downloads, stages, approves or installs needs its own explicit input. Each step prints the exact next command.

```bash
python uvp_guided.py init    --workspace ./uvp-demo
python uvp_guided.py select  --workspace ./uvp-demo
python uvp_guided.py inspect --workspace ./uvp-demo --i-approve-fetch
python uvp_guided.py stage   --workspace ./uvp-demo --i-accept-skills-only-partial
python uvp_guided.py adapt   --workspace ./uvp-demo
python uvp_guided.py approve --workspace ./uvp-demo --candidate-digest <digest from CANDIDATE_REVIEW.md>
python uvp_guided.py install --workspace ./uvp-demo --i-approve-install
python uvp_guided.py verify  --workspace ./uvp-demo
python uvp_guided.py demo    --workspace ./uvp-demo
python uvp_guided.py undo    --workspace ./uvp-demo
python uvp_guided.py status  --workspace ./uvp-demo
```

What each step does:
- `inspect` writes `INSPECT_REPORT.json`. It records the source commit, a SHA-256 for every source file, what is supported and unsupported, the filesystem effects, and the limits.
- `stage` builds the verbatim, inert Hermes package and the compatibility report.
- `adapt` applies only the verified deterministic rules (R-C001 usage lines, RES-LOCAL-1 resource localization) into a **separate candidate**. It leaves the stage untouched and writes `CANDIDATE_REVIEW.md`. The review shows the candidate digest, every changed span, what will and will not be installed, and the 16 connectors that stay inactive.
- `approve` binds your approval to that exact digest.
- `install` re-checks the following, and refuses on any mismatch:
  - the approval and the digest;
  - the manifest and source hashes;
  - that `plugin.yaml` and `__init__.py` are unchanged from the stage;
  - the target path;
  - links and junctions;
  - that nothing would be overwritten.

  It then copies the candidate and enables it. If the installed digest differs from the approved one, it rolls back.
- `verify` runs real Hermes resolution of the installed plugin.
- `demo` only **prepares** a three-Skill prompt and prints the command; running that command is a separate, paid step that UVP never takes for you.
- `undo` restores the plugin directory and `config.yaml`, and writes an exact, classified diff of the whole home (`UNDO_RECEIPT.json`).

**Clean-home run** (fresh disposable home, Hermes v0.22.7, [evidence](docs/evidence/p6-14/), [report](docs/P6_14_CLEAN_HOME_E2E.md)):
- 11 of 11 commands passed, with 5 human decisions, 0 model calls and 0 manual file operations. It took about 4 minutes, 2.5 of them in Hermes's first-run bootstrap.
- The installed digest equals the approved candidate digest.
- The documented usage line resolves and receives its argument.
- `CONNECTORS.md` opens and says the connectors are NOT connected.
- After `undo`, the plugin's 35 files are gone and `config.yaml` is byte-identical. The home is **not** byte-identical: UVP and Hermes backups, Hermes update receipts and Hermes's skill-usage ledger remain, each attributed in the report.

In the recorded run, a test driver typed the approval digest from the review file, and the evidence labels it that way.

## How it compares with Hermes's own importer

Hermes's `agent-importers` plugin documents that it copies Skills into `~/.hermes/skills/claude-code-imports/` and skips commands. UVP instead:
- pins the source commit and verifies it;
- keeps the originals byte-identical;
- reports unsupported capabilities by name (`SKILLS_ONLY_PARTIAL`);
- rewrites only what a deterministic, evidence-pinned rule covers;
- installs as a namespaced plugin with rollback.

This comparison is **documentation-based** ([`importer_comparison.py`](importer_comparison.py)). The 0.7.1 Migration Doctor test ran the official importer on a synthetic skill and reproduced the broken document link; the slash-command case was not checked.

## Honest limits

- **Semantic equivalence between Claude and Hermes is NOT ESTABLISHED.** A model followed the ported Skills once (run-001). That is functional evidence, not equivalence.
- **Bounded LLM-NLI check:** one operator-approved run, 5 calls, $0.08 at list price. The result is diagnostic only: 1 of 6 verdicts was accepted, and every other one was routed to human review or discarded ([report](docs/P6_13_NLI_EXPERIMENT_REPORT.md)). That run also found that Hermes v0.22.7's `ctx.llm` ignores a plugin's `max_tokens` on the native Anthropic provider.
- **What is not ported:** connectors (MCP/OAuth), hooks, agents and commands.
- **Safebox is policy, not a sandbox.** It has 3 confirmed bypasses.

## P6 v0.6.0 hackathon prototype — EXPERIMENTAL

The pinned foreign target is Anthropic's Claude/Cowork product-management package with three demonstrable Skills: `synthesize-research`, `write-spec`, and `roadmap-update`. A synthetic eight-interview fixture supports an evidence-grounded three-step research → PRD → roadmap task.

**Historical pilot results, 2026-11-11** (details in the [runbook](docs/P6_OPERATOR_RUNBOOK.md)):

- **Tests:** Windows 427 OK (4 skipped) at `413b22e` (P6.12). Clean Ubuntu Python 3.12: 360 OK (2 skipped) on `525e3e7`. GitHub-hosted CI is `BILLING_BLOCKED / NOT_EXECUTED`.
- **Source and stage:** the pinned source is staged inert, and all 14 files match the upstream git blobs.
- **Generated package:** Doctor and validate PASS.
- **Deterministic compatibility engine:** maps 7 of 8 Skills with **0 model calls**. It reports unsupported connectors and the unresolvable `../../CONNECTORS.md` instead of hiding them. See [P6_COMPAT_ENGINE.md](docs/P6_COMPAT_ENGINE.md).
- **Runtime checks** in a disposable Hermes home (v0.22.7): namespaced registration, `skill_view` resolution, refusal of `..` traversal and slash-argument delivery all PASS.
- **One three-Skill Hermes run** loaded all three ported Skills and wrote three artifacts. It is accepted as functional execution evidence.
- **Cross-host semantic equivalence: NOT ESTABLISHED.** See the [final review reports](docs/final-review/).
- **Historical UVP validation** passed at `3bd461d`. The Catalog pin and its exact test and scanner results are recorded with the external review package. The isolation executables and private-API research drivers are preserved in the [historical source archive](docs/HISTORICAL_RESEARCH.md), outside the Catalog tree. [Final review ledger](docs/final-review/FINAL_REVIEW_LEDGER.md)

### Feature status

| Status | Features |
|---|---|
| **IMPLEMENTED** (tested; on by default where applicable) | Inert pinned staging with byte-preserved originals; unsupported-capability reporting (`SKILLS_ONLY_PARTIAL`); deterministic compatibility engine (`compat_engine.py`) with registry evidence pins; candidate promotion gate + rejected-candidate ledger; P6.12 install / update / rollback / removal for disposable homes (`install_ops.py`, exercised with the real Hermes CLI); P6.13 guided CLI (`uvp_guided.py`) and deterministic package adaptation (`adapt_package.py`: R-C001 usage lines, RES-LOCAL-1 resource localization) |
| **EXPERIMENTAL** (tested as library, callbacks or a TEST-ONLY harness; not registered by `register()`) | P6.7 semantic review loop (deterministic evaluator; LLM NLI evaluator: one bounded paid run, diagnostic only); P6.8/P6.12 authenticated Skill-continuity handoff (`skill_continuity.py`); P6.9 Safebox (**POLICY_ONLY / NOT_ISOLATED**, 3 confirmed bypasses) and P6.12 isolated task (**LIMITED_WORKLOAD_ISOLATION**) in the [historical source archive](docs/HISTORICAL_RESEARCH.md); P6.11 routing + digest-validated lazy loading (`lazy_routing.py`) |
| **NOT_VERIFIED** | Cross-host semantic equivalence; OS isolation of the LLM, Hermes or Skill instruction delivery; billed-token cost savings (no offline tokenizer). Current-pin GitHub-hosted CI belongs to the Catalog review. |
| **ROADMAP** | Connector/OAuth porting; hooks/agents/commands porting; interactive E2E and a Claude-side baseline; automatic multi-Skill orchestration; general cross-agent migration |

The Safebox is policy at Hermes tool dispatch, **not a sandbox**. Slash invocation, `-s` preload and a validate-then-swap race bypass it ([adversarial matrix](docs/P6_12_ADVERSARIAL_MATRIX.md), [security boundaries](docs/P6_12_SECURITY_BOUNDARY_REPORT.md)). Context sizes are exact character counts with a chars/4 approximation, not billed tokens. Details: [P6.12 integration report](docs/P6_12_INTEGRATION_REPORT.md), [P6.8–P6.10](docs/P6_8_TO_10_CONTINUITY_SAFEBOX_ISOLATION.md), [P6.7](docs/P6_7_SEMANTIC_REVIEW.md).

Components on branch `feat/uvp-p6-foreign-multiskill`:

- `uvp_p6_cli.py`: explicit pinned-source fetch and inert partial-skill staging; no automatic install.
- `uvp_p6_stage.py`: SHA-256 source inventory; source-verbatim originals; generated Hermes `plugin.yaml` and namespaced `ctx.register_skill` entrypoint; unsupported MCP/OAuth connectors explicitly excluded.
- `/uvp --p6-preflight`: current Hermes Skill name collision report.
- `/uvp --p6-adapt` and `--p6-apply`: local operator commands for staging only. Each shows the operator-selected absolute stage path, which can be outside plugin data. A fresh approval permits one bounded model call for the patch candidate. Applying it requires its exact SHA and another fresh approval.
- `/uvp --p6-defaults` and `--p6-defaults-undo`: each domain asks separately; only installed Skill names are eligible; persistent mapping is reversible and never grants runtime permissions.
- `/uvp --p6-recipe`: outputs a prompt to submit in a new user turn; **does not** perform skill_view calls or claim execution.
- `compat_engine.py` / `compat_cli.py` and the `compat_rules.json` registry: deterministic 1:1 and composition mappings first, residual extraction next, and the approval-gated AI fallback last.
- The original target probe and runtime resolution drivers are recorded in the [historical source archive](docs/HISTORICAL_RESEARCH.md).

**Still incomplete:**
- the guided installer (`uvp_guided.py`) covers the one pinned package only;
- an interactive E2E and a Claude-side baseline for semantic comparison;
- a sandboxed write boundary for E2E runs (`HERMES_WRITE_SAFE_ROOT` was not set in run 001).

This pilot is **SKILLS_ONLY_PARTIAL**, not full Claude plugin equivalence.

See [P6 operator runbook](docs/P6_OPERATOR_RUNBOOK.md) and [acceptance contract](docs/P6_FOREIGN_MULTISKILL_HACKATHON.md). The earlier P5 v0.5.6 baseline remains separate and verified.

## Scope

- Detect losses instead of silently dropping unsupported features.
- Deterministically stage selected Claude Code slash commands for Hermes; preserve original command content as far as supported.
- Keep **text transport**, **operator semantic review**, and **runtime verification** separate.
- Require explicit per-command approval before registration and a pre-import integrity gate for generated adapters.
- Preserve function-specific Capability Passports and update impact analysis.

**P2/P3 previews:** `/uvp <prompt>` and `uvp_route` return an unexecuted route plan; `/uvp --candidates <task>` queries only visible Skill names and returns unapproved, non-executable candidates. The bundled approval registry remains empty.

**P4 proof-of-concept:** `/uvp --arxiv-plan <versioned-id>` builds a no-network plan. The standalone `uvp_arxiv_cli.py` requires a separate interactive, exact-request human confirmation to attempt a single pinned arXiv API GET and write a receipt. It is a UVP-owned bounded adapter, **not** execution of Hermes's `arxiv` SKILL.md. [P4 design and safety](docs/P4_ARXIV_BOUNDED_LOOKUP.md).

**P5 Hermes slash command.** A user can run `/uvp --arxiv-execute <id> <exact-request-sha256>` after enabling the bounded arXiv lookup in that profile. Execution requires a concrete `cli` or `tui` surface from `ctx.session_surface()` and fresh Hermes `ask_choice` approval. `/uvp --surface` reports sanitized surface information. The model-visible `uvp_route` previews only.

**Not yet supported:**
- automatic conversion of arbitrary cross-agent plugins (only the pinned P6 pilot is demonstrated);
- connectors, hooks, agents or commands beyond Skills;
- general semantic equivalence;
- protected approvals against malicious local processes;
- automatic multi-Skill orchestration. The P6 three-Skill run used an explicit, operator-submitted recipe prompt.

## Offline checks

From a reviewed v0.5 development worktree (P5 not yet verified):

```powershell
python -m unittest discover -s tests -v
```

The Windows `WINDOWS_REPAIR_SMOKE.ps1` dry-run Stage 1 does not run Hermes doctor/validate without explicit acknowledgment and a separately verified external adapter digest. A disposable `HERMES_HOME` is **not** an OS sandbox.

Do not run `INSTALL_WINDOWS.ps1` against production while this candidate remains runtime-unverified. For the **named disposable Windows test profile only**, `scripts/UPDATE_TEST_UVP.ps1` performs a staged Doctor check, backup and reversible install of v0.5.6, without enabling network access.

## References

- [Hermes Agent](https://github.com/NousResearch/hermes-agent)
- [Hermes agent importers](https://hermes-agent.nousresearch.com/marketplace/agent-importers)
- [Hermes plugin development](https://hermes-agent.nousresearch.com/docs/developer-guide/plugins)
- [Roadmap](docs/ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## License and affiliation

MIT licensed. Evidence files under `docs/evidence/` quote excerpts of Anthropic's Apache-2.0 `knowledge-work-plugins/product-management` Skills. The license copy is in `docs/evidence/LICENSE-anthropics-knowledge-work-plugins-Apache-2.0.txt`; see [ATTRIBUTION_AND_LICENSE](docs/final-review/ATTRIBUTION_AND_LICENSE.md). **Independent community project; not an official Hermes / Nous Research or Anthropic component.** This public repository does not include DIAPORIA's private orchestration, general Change Journal, or Failure Intelligence.
