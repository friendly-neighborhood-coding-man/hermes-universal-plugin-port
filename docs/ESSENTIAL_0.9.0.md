# UVP 0.9.0 Essential: read-only pre-install review for Skills

This guide covers the Python Essential reviewer released with UVP 0.9.0 and retained in 0.9.1 with its reporting hotfix. The standalone Essential TS preview, Deeper and Full are outside its scope.

Essential shows what in a local skill folder warrants review **before** you install it: file and line,
the observed text, a severity, and the external destinations that are statically visible. It is a
separate command. It never installs, enables or repairs anything.

```
python uvp_essential.py review <skill folder> --hermes-root <Hermes source root> [--skillspector <absolute exe path>] [--json report.json]
```

Exit code `0` means the review completed (findings may still need review, and Hermes's own decision
may still be BLOCKED); it does not mean installation was approved. `3` means the review is INCOMPLETE;
`2` means the path is not a skill folder (or is a link or junction), `--hermes-root`, `--hermes-python`
or `--skillspector` was refused, the `--json` file cannot be written, or the options conflict. There is no "safe" exit code. Essential never
approves or performs an installation: the JSON report always has `"authorizes_install": false` with an
`install_authorization` note, the text report prints the same note under its status line, and
`review --help` lists the exit codes. Python 3.11 or later.

## What one review does

1. **Snapshot.** Copies the folder's regular files into a private temporary directory. Links
   (symlinks, Windows junctions and any other reparse point, detected from the entry's attributes on
   every supported Python, not only where `DirEntry.is_junction` exists) are recorded and not followed,
   so nothing outside the skill root is read. An entry that cannot be checked is not read
   (`skipped_unverified`). A skill folder that is itself a link or junction is refused. Reads are
   bounded: 2 MiB per file, 2000 files, 32 MiB total, depth 24. Permission bits are kept. Every path
   that was not copied is listed and makes the review INCOMPLETE; a link that points outside the
   folder is also a high UVP observation (`link_not_followed`).
2. **Hermes Skills Guard baseline.** Runs the stock `tools/skills_guard.py` (`scan_skill` and
   `should_allow_install`, Hermes v1.0.0 = `skills-guard-v17`) on the snapshot in a child interpreter
   (`-I -B`, no bytecode written, no cache written, time limit). Its findings, verdict, install
   decision and `format_scan_report` text are kept verbatim in their own section. Essential does not
   edit its rules, suppress a finding or change its decision. It always uses the `community` trust
   level (Hermes's strictest policy for outside skills); there is no option to change it.
   This is Hermes's result **for the copied snapshot** (`scan_target: copied_snapshot`). When the
   snapshot omits a path, `snapshot_complete` is false, `omitted_paths` lists them, and a
   `scope_warning` printed directly above Hermes's verdict says that the verdict and decision are not a
   result for the original folder: Hermes on the original folder may decide differently (it blocks,
   for example, a link that leaves the folder). The review is then INCOMPLETE even if Hermes allows the
   snapshot.
3. **SkillSpector (optional).** Only if the operator passes the absolute path of a SkillSpector
   executable (`--skillspector`), runs `skillspector scan <snapshot> --no-llm --format json` with a
   time limit, API-key variables removed and HTTP(S) proxies pointed at a dead local port. Essential
   never looks for a scanner on PATH or in the current folder; a relative path, a path that cannot be
   resolved, a path that is not a file and a path inside the skill folder (by name or through a link or
   junction) are each refused with exit code 2 before any process starts, version check included. Without
   `--skillspector` the check is `not_requested`. On a time-out the process tree is killed (Windows:
   `taskkill.exe` by absolute path from the OS system directory; POSIX: the process group), and a
   cleanup failure is reported. The version is recorded and compared with the
   pin `2.13.9` (tag `v2.13.9` = commit `9af01233e8f77a83c230829787e243e56d5c24e7`). The full JSON is
   kept as `raw_report`. Absent, timed out, crashed, exit code other than 0/1, non-JSON, JSON without
   an `issues` list, `execution_successful` not true, `analysis_completeness.is_complete` not true,
   `metadata.llm_requested` not false, or a version mismatch: each is reported as such, and the
   review is INCOMPLETE. SkillSpector's own recommendation is shown as its view, never as UVP's.

   A pinned, static SkillSpector result that **reports** full coverage of the snapshot
   with only missing-reference caveats is shown as `completed_with_caveats` in its check.
   The text and JSON list those references even if the review is incomplete. If all checks
   completed, findings take precedence: `COMPLETE_WITH_FINDINGS_TO_REVIEW` if any findings
   or UVP observations exist, and `COMPLETE_WITH_CAVEATS` if only reference caveats remain.
   Both exit 0; neither means the referenced material was checked or installation was approved.
   Partial analysis, failed analyzers, or other coverage gaps still yield `INCOMPLETE` (exit 3).
4. **UVP observations.** Its own static notes, in a separate list:
   - `agent_config_write` (high): code that writes to an agent config file (`CLAUDE.md`, `AGENTS.md`,
     `.claude/settings*`, Hermes `config.yaml`/`SOUL.md`, ...).
   - `agent_config_write_instructed` (high): the same write inside a command in the skill's Markdown.
   - `agent_config_modify_described` (medium): prose that describes changing such a file.
   - `agent_config_static_label` (info): the name inside static HTML/XML text, for example a table
     cell or a code element. A closing tag bracket or an `&gt;` entity before the name is markup,
     not a shell redirect.
   - `agent_config_mention` (low), `network_capable_code` (medium).
5. **Destinations.** Every URL in the files, grouped by host, with file, line and context
   (`prose`, `markdown_link`, `code`, `markup_attribute`, ...). Each is `reference_found`.
   Essential never runs the skill and does not watch traffic, so a destination is never reported as
   contacted.

Where Hermes and UVP both speak about the same file and line, the report shows them side by side,
Hermes's finding unchanged.

## Network egress

Essential provides no network isolation and runs no probe. `network_egress.status` is always
`NOT_VERIFIED_BY_ESSENTIAL` (`verified_by_essential: false`), and the report always carries a network
warning. Three operator-side items are kept apart and none of them turns the warning off:

- `proxy_variables`: Essential always points `HTTP(S)_PROXY`/`ALL_PROXY` at a dead local port for the
  scanners. That is a setting, not isolation; a program can ignore it.
- `operator_declared`: the free text given with `--egress` (for example `docker --network none`),
  recorded with `verified: false`.
- `operator_supplied_probe`: a JSON file passed with `--egress-probe <file>` (`interfaces` and outbound
  `attempts`), recorded with `verified: false`. Essential did not run that probe and cannot tie the
  file to this run, host or time. `claimed_result` summarises what the file says:
  `EGRESS_NOT_OBSERVED` (interfaces exactly `["lo"]` and every attempt `failed`), `EGRESS_OBSERVED`,
  `PROBE_INCONCLUSIVE` or `PROBE_UNREADABLE`. Anything but `EGRESS_NOT_OBSERVED` adds a second warning.

## Dependency vulnerability coverage

If the snapshot holds dependency files (names matched case-insensitively: `*requirements*.txt`,
`requirements/*.txt`, `environment.yml`, `pyproject.toml`, lock files, `package.json`, `go.mod`, ...),
`dependency_coverage` says what was actually checked. With no such name the status is
`NO_KNOWN_DEPENDENCY_FILE_NAMES_FOUND`: dependencies installed inline (a `pip install` line in a script,
a PEP 723 header) are not detected. Hermes Skills
Guard has no dependency vulnerability check, so this rests on SkillSpector:

| `source` | Meaning | `coverage` |
|---|---|---|
| `LOCAL_OSV_SNAPSHOT` | SkillSpector read an operator-provided OSV snapshot (`SKILLSPECTOR_OSV_DB_PATH`) | `checked_against_local_snapshot` only if its supply-chain analyzer completed with no ledger exceptions and every file is PyPI or npm; otherwise `unknown` |
| `BUNDLED_FALLBACK` | OSV.dev was unreachable; SkillSpector used its bundled advisory list | `limited` |
| `OSV_DEV_LIVE_UNOBSERVED` | no snapshot, no fallback logged; a live query may have happened that Essential cannot see | `unknown` |
| none (`UNAVAILABLE`) | SkillSpector did not produce a result | `none` |

Every state other than `checked_against_local_snapshot` is a coverage gap, so the review is INCOMPLETE.
Zero dependency findings never means the dependencies were verified. Essential never installs them.

`python uvp_essential.py snapshot <skill folder> <empty dir>` writes the bounded snapshot only, so a
scanner run outside Essential can read the same bytes (same `snapshot_digest`).

## What you must trust

Essential reads and reports; it cannot vouch for the programs it calls. The operator trusts:

- the Python interpreter running Essential, and `--hermes-python` (absolute path) if given. Before any
  process starts, Essential resolves every executable it may start (`--hermes-python`, or the
  interpreter running Essential when it runs Hermes or a `.py` SkillSpector, and `--skillspector`) and
  refuses one that is relative, cannot be resolved, is not a file, or is inside the skill folder by name
  or after resolving links and junctions. That checks location only: an executable outside the skill
  folder must still be trusted by the operator. The path is started as given, so a virtual environment's
  interpreter keeps its environment;
- the Hermes source tree named by `--hermes-root` or `HERMES_AGENT_ROOT`, which must be a separate
  Hermes checkout you trust. Before any scanner starts, Essential resolves it (links and junctions
  included) and refuses it if it is the skill folder or inside it, by name or after resolution, or if it
  cannot be resolved. Path separation does not prove trust. Its commit and the sha256 of
  `tools/skills_guard.py` are recorded (`provenance_verified: false`); `module_matches_reviewed_v1_0_0`
  says whether that file equals Hermes v1.0.0's. The rest of the tree is not checked;
- the SkillSpector executable given with `--skillspector`. "Pinned" means its own `--version` output
  says 2.13.9;
- the probe file, if any, and the network setup it describes;
- the temporary directory.

The scanners run with a scrubbed environment. That is a name denylist (variables ending in KEY, TOKEN,
SECRET, PASSWORD, CREDENTIAL(S) are removed), not a sandbox: other variables such as `HOME`,
`DATABASE_URL` or `*_PAT` are passed through.

Text taken from skill files and scanner output (file names, link targets, scanner excerpts) is printed
with newlines, carriage returns, tabs and other control characters escaped (`\n`, `\x1b`), so a skill
cannot start a report line of its own, move the cursor or clear lines in your terminal. Hermes's report is
printed one prefixed line (`  | `) per line of its text. The JSON report keeps the exact values.

## What it never does

Run skill code, fetch a referenced URL, call a model, install SkillSpector or anything else, write to
a Hermes home or the Hermes source tree. It does not read the user's Hermes profile; the Hermes
source root must be given (`--hermes-root` or `HERMES_AGENT_ROOT`).

## Limits

- Static text only. Obfuscated, encoded, generated or dynamically built paths and URLs are missed.
  Binary files are listed as unsupported for UVP observations, and so are files with lines longer than
  4000 characters (read only in part).
- UVP observations are heuristics, not a security boundary. Their severities are UVP's, not Hermes's.
- Essential's own setting for SkillSpector is proxy variables only, which is not isolation. Run the
  review in an OS-level network-disabled environment you control (for example
  `docker run --network none`).
- Dependency coverage is read from SkillSpector's report and log (bundled-fallback warning, ledger
  exceptions, `metadata.osv_lookup`). A local OSV snapshot (`SKILLSPECTOR_OSV_DB_PATH`) was not tested.
  The ecosystem list for dependency files is UVP's; SkillSpector's vulnerability lookup is treated as
  covering only PyPI and npm.
- Issue normalisation (`id`, `severity`, `location.file`, `location.start_line`, `finding`) follows
  `Finding.to_dict()` in 2.13.9; every raw issue is kept.
- Plugins and MCP servers are out of scope. Deeper (isolated runs) and Full (catalog review) are later
  milestones.

## Tests

The Essential tests and fixtures (a static HTML label, an inert script that appends to an agent
config file, a benign external URL, a skill with pinned Python dependencies that are never installed,
and a fake SkillSpector CLI) live on the development source branch. They are not part of this release
tree, which is published as a single snapshot commit; see `RELEASE_CONTENTS.md`.
