# Migration Doctor (0.7.1)

The Doctor repairs one kind of damage that Hermes's official `agent-importers` plugin can leave behind: a link in an imported `SKILL.md` that points outside the skill folder. The flow is diagnose → plan → review the candidate → approve and apply → verify → rollback. Each step is a separate command of `uvp_repair.py`, and each prints the next one.

## What it needs

- A disposable Hermes home with an empty `.uvp-disposable` file in it. The Doctor refuses any other home.
- Skills already written by `hermes import-agent` into `skills/<agent>-imports/`. Only `claude-code` imports have been run; the `codex-imports` and `cursor-imports` folders are accepted but untested.
- The original source checkout, named with `--origin <skill>=<source dir>::<path/to/skill>`. The repair copies the missing document from there. Without it the finding stays `INSUFFICIENT_EVIDENCE`.
- A new, empty work directory outside the home. Reports, candidates, the backup, the journal and the one-time approval ledger live there.
- Absolute paths without symlinks or junctions. Linked paths are refused.

## Walkthrough on a synthetic skill

This is the run recorded for 0.7.1 on Hermes v0.23.6 `a6d60eda2aa6`, Windows 11, with no credentials and no model calls. The source has two benign skills. `doc-ref-demo` says `read [the field guide](../../GUIDE.md)`, and `GUIDE.md` sits two folders up. `plain-notes` has no links.

1. **Import with Hermes.** `hermes plugins install agent-importers`, `hermes plugins enable agent-importers`, then `hermes import-agent claude-code --source <source>/.claude --yes`. Both skills land in `skills/claude-code-imports/`.
2. **The broken reference.** Hermes's `skill_view("doc-ref-demo", file_path="../../GUIDE.md")` returns `Path traversal ('..') is not allowed.`
3. **Diagnose.** `uvp_repair.py doctor --home <home> --work <work> --origin doc-ref-demo=<source>::.claude/skills/doc-ref-demo` reports runtime `PASS`, final gate `HOLD` and one finding, `F-RES-doc-ref-demo-b893c081`, `BROKEN_RELATIVE_RESOURCE` for `../../GUIDE.md`.
4. **Plan.** `plan` proposes `RES-LOCAL-1` for that finding (`DETERMINISTIC_REPAIR_AVAILABLE`).
5. **Preview.** `candidate --finding F-RES-doc-ref-demo-b893c081` builds the repaired copy in the work directory and prints its digest and this diff. The installed skill stays byte-identical.
   ```diff
   -Before labelling notes, read [the field guide](../../GUIDE.md).
   +Before labelling notes, read [the field guide](GUIDE.md).
   ```
   The candidate also adds `GUIDE.md`: a one-line change notice naming the source file, its commit and SHA-256, then the original bytes.
6. **Unapproved apply is refused.** Each of these leaves the skill unchanged: no `--approve-digest`, a wrong digest, the right digest without an interactive terminal, a `--test-driver` flag (it does not exist), and a typed confirmation that does not match.
7. **A changed candidate is refused.** After review, one byte is added to the candidate's `GUIDE.md`. `apply` with the reviewed digest and a correct typed confirmation stops with `approval does not match the current candidate digest`.
8. **Approve and apply.** With the reviewed bytes restored, `apply --approve-digest <digest>` and typing `APPLY <last 12>` commits the candidate. The installed digest equals the approved one. A second `apply` with the same approval is refused as a replay.
9. **Verify.** `verify` reports `RUNTIME_VERIFICATION`, `FUNCTIONAL_COMPATIBILITY` and `REPAIR_VERIFICATION` `PASS`, every acceptance test for the repair passed (five in this 0.7.1 run; since 0.8.0 a `RES-LOCAL-1` repair has seven, adding the journal-and-installed-bytes check and the no-leftover check), final gate `PASS`, and `GUIDE.md` opens. `INSTALL_INTEGRITY` is `NOT_VERIFIED` and not required: the Doctor does not check the importer's own result. Hermes's own `skill_view("doc-ref-demo", file_path="GUIDE.md")` now succeeds and serves the guide text. `plain-notes` and the source checkout are unchanged.
10. **Roll back.** `rollback` reports `ROLLED_BACK`: `SKILL.md` is byte-identical to its bytes before the repair, and `GUIDE.md` is gone, as it was. The whole skill folder equals the import. Hermes refuses `../../GUIDE.md` again, a second rollback is refused, and `verify` is back to `HOLD` with the original finding.

## What "opens in Hermes" means here

The Doctor's own check runs in the home's Hermes runtime and uses only names the Hermes plugin guide lists as public and covered by its compatibility contract: `tools.skills_tool.find_all_skills`, `skill_search_dirs`, `locate_skill` and `skill_lookup_path_error`, and `agent.file_safety.get_read_block_error`. It follows what `skill_view` does for a `file_path`: refuse `..` and absolute paths, stay inside the skill folder, require a regular file, honour Hermes's read block list, and read the bytes. It does not call `skill_view` itself, which is not on that list and can render skill text. The recorded run also called Hermes's `skill_view` directly from the test harness, outside the release tree, to confirm the same results.

## Not covered

- Skills only. No package installs, MCP servers, OAuth or accounts, hooks or commands.
- No model calls, so the repaired skill's behaviour is not verified.
- `HOST_ARGUMENT_TOKEN` (`$ARGUMENTS`) and declared dependencies are reported, never repaired. Slash-command resolution is not checked, because no public Hermes helper covers it.
- Scan scope: inline links `[text](target)` in `SKILL.md`, with or without a title. Reference-style links, links in other files of the skill, and links inside the copied document are not scanned.
- One repair rule, `RES-LOCAL-1`, for `.md`, `.markdown` and `.txt` documents of up to 256 KB. A link inside the skill folder, a URL, an absolute path or a backslash path, a document outside the pinned source, a link, junction or hard link anywhere between the source root and the document, a missing source, or a destination name that already exists is reported, not repaired. Other file types, and file names that match the catalog's secret-name and ignore lists, need your decision (`REQUIRES_USER_DECISION`). The name checks do not scan document contents for secrets. `candidate` prints the full text of every added file; review it locally, and do not approve or share the output if it contains secrets.
- A failed apply puts the original skill back and can be retried; the old journal is kept as `journal-<id>.failed-<n>.json`. If the original cannot be put back, the Doctor stops with `MANUAL INSPECTION REQUIRED` and leaves the backup in the work directory.
- Rollback only uses the skill folder and backup paths the Doctor derives itself, and refuses a journal that names any others. It copies the backup to `<skill>.uvp-restore`, checks it against the bytes from before the repair, and only then swaps it in with two renames; the backup itself is never modified. If a step fails, the attempt is recorded in the journal and the state file. When the repaired skill is back in place unchanged, the Doctor says running rollback again is safe. Otherwise it says `MANUAL RECOVERY REQUIRED`, gives the steps, and refuses further rollbacks; the verified backup stays in the work directory.
- If the skill changes while apply runs, so that the installed bytes are not the approved candidate, the journal says `MISMATCH`, the apply is recorded, `verify` holds, and `rollback` restores the verified backup.
- If a rollback restores the skill but cannot remove the moved-aside copy, it exits non-zero with `ROLLED BACK, cleanup incomplete` and states the two facts separately: the restore is complete and byte-identical, and the named folder must be removed. Do not run rollback again; `verify` holds until the folder is gone.
- If a rollback was interrupted (a staged `.uvp-restore` or a moved-aside `.uvp-rolledback` is on disk), `rollback` touches nothing. It says whether the backup in the work directory still matches the bytes from before the repair, and gives the next step for the folders it found. When the state is ambiguous it says so and does not guess.
- If apply commits but cleanup of the old skill folder fails, the Doctor reports `APPLIED, cleanup incomplete`, records the apply, and keeps `verify` at `HOLD` until the `.uvp-old` folder is removed and every acceptance check passes. Rollback works in that state.
- The Doctor does not drive `hermes import-agent`; run the importer yourself.
- Runtime discovery reads the home's `installs/*/facts.json`, as `uvp_guided.py` does. A Hermes release that moves that file makes the Doctor stop with `UVP REPAIR HOLD: could not resolve the Hermes runtime`, never `PASS`.
- `INSTALL_INTEGRITY` is always `NOT_VERIFIED`: the Doctor does not check what the importer reported. It does not count toward the final gate.

## Ported from v0.7.0

The engine (`migration_repair.py`), the CLI (`uvp_repair.py`) and their tests come from the v0.7.0 snapshot `e8999db`, with these changes: the runtime check uses only the public helpers above; trees refuse hard links as well as links and junctions, and operator paths use the catalog line's `port_core` checks; the hidden `--test-driver` apply flag is gone; the Doctor refuses a home without the marker; rollback refuses a changed skill or backup, runs once, and reports a per-file comparison. Not ported: the official-import preflight and apply scripts and `official_import_assurance.py`, the extra rules in `repair_rules.py` (`RES-CLOSURE-1`, `SKILL-REF-1`, `INPUT-VARS-1`), the dogfood scripts and reports, and the CI workflow.
