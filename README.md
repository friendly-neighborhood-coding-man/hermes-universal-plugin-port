# Hermes Universal Port

**Find and repair supported breakage in skills imported into Hermes.**

An importer can copy a skill and still leave its documentation links or slash commands broken. UVP shows what failed, lets you review a supported repair before applying it, and keeps a rollback path. Try the [Migration Doctor walkthrough](#migration-doctor-fix-a-broken-document-link-after-hermes-import-agent) or see the [before/after example](#before-and-after-one-tested-package).

## Install UVP 0.9.1

Install the pinned [v0.9.1 release](https://github.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port/releases/tag/v0.9.1):

```sh
hermes plugins install https://github.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port.git --ref 52a864da6f651aeb00e5e3a904ba00ba00b7a009
```

This is the custom Git route, not the Hermes catalog pin. If Hermes blocks installation, read its findings; do not bypass the scanner. If the plugin is disabled, run `hermes plugins enable universal-plugin-port --no-allow-tool-override`. Open a new local Hermes session and run `/universal-port help`.

**Review a local skill before installing it.** The bundled [Python Essential reviewer](docs/ESSENTIAL_0.9.0.md) includes the 0.9.0 reporting hotfix. The Hermes-only example still returns `INCOMPLETE` (exit 3) when SkillSpector is skipped. A completed review is not install approval.

**Try Essential TS separately.** The [standalone Essential TS preview](https://github.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port/releases/tag/essential-ts-v0.1.0-preview.1) reviews one local skill with a deterministic static analyzer. It requires Node.js 24 and is not installed or called by the Hermes plugin. It ships under Apache-2.0 with a NOTICE; the UVP plugin remains MIT-licensed. Deeper is not included.

> UVP is an independent community project, not an official Hermes, Nous Research or Anthropic component. A disposable Hermes home is **not** an OS sandbox.

## Essential TS preview benchmark

This is the optional, standalone TypeScript scanner, separate from the Python Essential reviewer shipped with v0.9.1. The charts show the frozen baseline for an offline scan of one skill at a time (5b275b1).

![Warning rates on the same benchmark for Essential TS, NVIDIA SkillSpector and Hermes Skills Guard](https://raw.githubusercontent.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port/2bb61e0b4e620ed5aaa3d0cdc19b935c8adb8655/essential-ts/assets/essential-ts-scanner-comparison.png)

![Essential TS verdicts for each label, including Not assessed](https://raw.githubusercontent.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port/2bb61e0b4e620ed5aaa3d0cdc19b935c8adb8655/essential-ts/assets/essential-ts-frozen-verdicts.png)

The 556-case corpus includes development cases. The comparison chart omits 74 Suspicious-labeled cases; warning thresholds are not severity-equivalent. These are benchmark warning rates, not validated real-world detection or false-positive rates.

Use Essential TS as a first pass. If it reports Severe, Suspicious, or Not assessed, verify the cited files and cross-check with Hermes Skills Guard or SkillSpector. No warning is not install approval.

[How to run the preview](https://github.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port/blob/2bb61e0b4e620ed5aaa3d0cdc19b935c8adb8655/essential-ts/README.md) · [Remeasurement after two coverage fixes](https://github.com/friendly-neighborhood-coding-man/hermes-universal-plugin-port/releases/tag/v0.9.1#after-two-coverage-fixes-5bc1c9f)

## Before and after: one tested package

The pinned target is Anthropic's Apache-2.0 `knowledge-work-plugins/product-management`. The check uses three of its Skills, the real Hermes v0.22.7 resolver and `skill_view`, and **no model calls** (evidence: [before, fresh home](docs/evidence/p6-14/before-verbatim-fresh-home-001.json), [after, the installed candidate](docs/evidence/p6-14/)):

| What the installed Skill text tells the user or model to do | Verbatim copy in Hermes | The adapted candidate UVP installs |
|---|---|---|
| Run its documented Usage command (`/write-spec ...`) | **Fails**: the token does not resolve in Hermes | Resolves as `/ported-product-management:write-spec`; the argument is delivered |
| Open its referenced resource `../../CONNECTORS.md` | **Fails**: `Path traversal ('..') is not allowed.` | Opens; the file states the connectors are **NOT connected** |

This holds for all three pilot Skills. Both failures are real Hermes behaviour, not simulated. Each adaptation is recorded with before and after SHA-256 in `ADAPTATION_MANIFEST.json`, and `original/` stays byte-identical.

**Codex or Antigravity?** [Skills-only staging](#preview-codex-and-antigravity-skills-only-staging) is a preview in this release. It doesn't connect accounts or bring across MCP, hooks, or rules. Validate each staged package before installation.

<a name="essential-benchmark-556-static-reviews"></a>

## Bundled Python Essential benchmark: 556 static reviews

On the fixed SkillTrustBench v1.1 evaluation split, the two scanners surfaced different warnings. This table shows the share of each benchmark label with at least one HIGH or CRITICAL finding.

| Configuration | Malicious (316) | Suspicious (74) | Normal (166) | Review complete |
| --- | ---: | ---: | ---: | ---: |
| Hermes Skills Guard | 222 (70.3%) | 28 (37.8%) | 23 (13.9%) | 522/556 (93.9%) |
| NVIDIA SkillSpector, no LLM | 271 (85.8%) | 45 (60.8%) | 57 (34.3%) | 358/556 (64.4%) |
| Bundled Python Essential (both scanners + UVP observations) | 287 (90.8%) | 55 (74.3%) | 67 (40.4%) | 309/556 (55.6%) |

Warnings from incomplete reviews are included. These are warning rates by dataset label, not validated detection or false-positive rates. No Skill code was executed; Deeper was not evaluated. [Method, timing, and charts](docs/ESSENTIAL_BENCHMARK.md).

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
- **plan** checks applicable deterministic repairs first. `RES-LOCAL-1` copies the linked document from the pinned source next to `SKILL.md`, with a change notice, and rewrites the link. The rule only copies `.md`, `.markdown` or `.txt` files of up to 256 KB that are plain files inside the pinned source; a link, junction or hard link anywhere on the way is `UNSUPPORTED`, and a file name that matches the secret-name checks needs your decision. `ARGS-INSTR-1` rewrites a narrow whole-input `$ARGUMENTS` prose pattern to refer to Hermes's appended instruction. `RES-ASSET-1` can restore a permitted static asset from a pinned upstream blob without changing its bytes; the Hermes install scan still applies. Unmatched findings are reported as `DEPENDENCY_ACTION_REQUIRED`, `INSUFFICIENT_EVIDENCE`, `REQUIRES_USER_DECISION` or `UNSUPPORTED`, never guessed.
- **candidate** builds the repaired skill in the work directory and prints the diff, the full text of every added file, and its digest. The installed skill is not touched.
- **apply** needs the candidate's digest and the typed confirmation in an interactive terminal. There is no flag that skips the prompt. It refuses a wrong digest, a candidate that changed after you reviewed it, a changed plan or target skill, a replayed approval, a home without the marker, and links, junctions or hard links. If the apply fails part-way, the original skill is put back and you can retry; if it cannot be put back, the Doctor says MANUAL INSPECTION REQUIRED. The backup, journal and one-time ledger stay in the work directory.
- **verify** reports `INSTALL_INTEGRITY`, `RUNTIME_VERIFICATION`, `FUNCTIONAL_COMPATIBILITY` and `REPAIR_VERIFICATION` separately. `INSTALL_INTEGRITY` is reported `NOT_VERIFIED` because the Doctor does not check the importer's own result, and it does not count toward the final gate. Any `FAIL` or `NOT_VERIFIED` in the other three makes the final gate `HOLD`. `REPAIR_VERIFICATION` passes only if every acceptance test for each applied repair ran and passed; a test that cannot run counts as failed. The set depends on the flow. A `RES-LOCAL-1` repair has seven: Hermes still locates the skill, the rewritten link opens, every other skill still resolves, only the planned files changed, the source document is unchanged, the journal says `COMMITTED` and the installed bytes are the approved candidate, and no `.uvp-*` leftover folder sits beside the skill. A compatibility proposal has its own six ([docs/COMPAT_PROPOSALS.md](docs/COMPAT_PROPOSALS.md)). A repair whose journal is not settled (for example the skill changed during apply) is always checked, and holds.
- **rollback** refuses if the skill changed after the repair, restores the backup, and compares every affected file with its bytes from before the repair. It only touches the skill folder and backup that the Doctor itself derived, never paths taken from an edited journal. It stages and checks the restore before swapping it in, so the verified backup is never modified. Only a completed rollback is recorded as successful; a failed one says whether running it again is safe or manual recovery is required. See the walkthrough for manual recovery and verification limits.

Tested on Hermes v0.23.6 with the official `agent-importers` plugin and two synthetic skills ([walkthrough](docs/MIGRATION_DOCTOR.md)). Hermes refused the imported link; after the approved repair Hermes's `skill_view` opened it; after rollback the skill was byte-identical to the import and the link failed again.

Limits: disposable homes only, and skills only. The Doctor does not install packages, connect MCP servers or accounts, run skill code, or call a model, so the repaired skill's behaviour is not verified. A token finding alone does not prove that a slash command works. The Doctor does not drive the importer for you.

## Experimental (0.8.0): in-session AI suggestions

When a deterministic repair cannot cover a measured compatibility failure, `/universal-port propose-fix` can ask the model already selected in your local Hermes session for a small document patch. The command needs a work directory, the skill name, and bound evidence of the failing check. Hermes owns sign-in and model selection; a call may incur charges. UVP checks and shows the diff. It does not apply or execute the proposal. Its text checks are not isolation or a guarantee that rewritten instructions are safe.

In one Hermes 1.0.0 development run at `5718764`, the model resolved the remaining `policy-lookup` argument issue: the same acceptance check went from `5/7` to `7/7` in a disposable copy. This checked how Hermes passes the input and resolves resources, not a live policy-search response. See the [frozen test](docs/ACCEPTANCE_SESSION1_0.8.0.md).

After checking the repeated whole-input pattern on `3` matching skills and `11` unchanged controls in Hermes 1.0.0, the maintainers promoted it to `ARGS-INSTR-1`. The rule handles that pattern without a model call. Promotion is not automatic. It does not rewrite arbitrary placeholders or positional arguments. Empty-input behaviour was observed but preservation was not verified. See the [argument rule tests](docs/ACCEPTANCE_ARGS_INSTR_0.8.0.md).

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

<a name="feature-status-in-090"></a>

## Feature status in 0.9.1

| Feature | Status |
|---|---|
| Pinned Git install | Verified in fresh Windows and Ubuntu Hermes 1.0.0 profiles. Catalog versions are independent. |
| Bundled Python Essential | Read-only pre-install review for local skills. It does not override Skills Guard or approve installs. |
| Essential TS (preview) | Separate offline static scanner for one skill at a time. Requires Node.js 24, is licensed Apache-2.0, and is not installed or called by the plugin. |
| Claude/Cowork | Skills-only guided port for the pinned pilot package. Migration Doctor repairs supported patterns on imported skills. |
| `propose-fix` | Experimental. Uses the active Hermes model to suggest a text diff for review; never applies or executes it. |
| Codex and Antigravity | Skills-only staging preview. Staging does not install or run the result. |
| Full plugin or MCP conversion | Not supported. |

## Honest limits

- Cross-host semantic equivalence is not established. A working import, a readable link or a passed acceptance check is evidence for that specific behavior, not full feature parity.
- Hermes 1.0.0's classic CLI blocks `probe-local`, the GitHub URL shortcut, `install --confirm`, `resume` and `inspect-openclaw` under their existing session checks. This does not affect native `hermes plugins install`. TUI has not been tested.
- No MCP/OAuth connections, hooks, agents or arbitrary foreign commands are ported. A disposable profile is not a sandbox, and AI proposal text checks are not isolation.

## Offline checks

After installation, `/universal-port help` is the no-model smoke check. From a checkout of the release, `python -B uvp_repair.py --help` displays the standalone Migration Doctor commands without running a repair. The installable tree omits `tests/`; run `python -m unittest discover -s tests -v` only from a development checkout that contains the suite. See [Release contents](RELEASE_CONTENTS.md).

For the earlier P2–P6 experiments, hackathon measurements and v0.5 checks, see the [historical research archive](docs/HISTORICAL_RESEARCH.md).

## References

- [Hermes Agent](https://github.com/NousResearch/hermes-agent)
- [Hermes agent importers](https://hermes-agent.nousresearch.com/marketplace/agent-importers)
- [Hermes plugin development](https://hermes-agent.nousresearch.com/docs/developer-guide/plugins)
- [Roadmap](docs/ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## License and affiliation

MIT licensed. Evidence files under `docs/evidence/` quote excerpts of Anthropic's Apache-2.0 `knowledge-work-plugins/product-management` Skills. The license copy is in `docs/evidence/LICENSE-anthropics-knowledge-work-plugins-Apache-2.0.txt`; see [ATTRIBUTION_AND_LICENSE](docs/final-review/ATTRIBUTION_AND_LICENSE.md). **Independent community project; not an official Hermes / Nous Research or Anthropic component.** This public repository does not include DIAPORIA's private orchestration, general Change Journal, or Failure Intelligence.
