# UVP 0.9.0 release candidate: what ships

The installable tree is this commit. Hermes's Git installer clones it at the pinned SHA, and its install scan reads every file except `.git`, caches and virtual environments.

## How this tree maps to its source
This release is a single snapshot commit whose parent is the published v0.8.0 commit `cd1acd8224aa36d9cd4302ca13b23348846c3090`. Its tree is the tree of the 0.9.0 development source commit with `tests/` removed; every other file is byte-identical. The development history (the source branch and its commits, with the Essential tests and fixtures) is not part of this release and is not needed to install or run it. The exact source commit and both tree hashes are recorded in the release review handoff, outside the repository, because a commit cannot name its own hash. A reviewer with the source branch can check the mapping with `git diff --stat <source commit> <this commit>`, which lists only files under `tests/`.

| Not in this tree | Why it is development-only |
|---|---|
| `tests/` | The 0.9.0 Essential tests and fixtures, including an inert script that writes to an agent config file, a skill with pinned dependencies that have public advisories, and a fake scanner CLI. Fixtures deliberately contain hostile strings. No runtime module reads them. |

The older offline unit tests, frozen acceptance fixtures and Hermes E2E harness tests are not on this line either: the 0.8.0 release tree had already left them in the 0.8.0 source commits. Audit evidence for 0.9.0 (scanner logs, container runs, review handoffs) is kept outside the repository.

One development helper depends on `tests/`: `semantic_review.verify_candidate_in_temp`, reached only from `semantic_review_cli.py`, runs `unittest` discovery in `tests/`. In the installable tree it finds no tests. Run it from the source commit.

## What ships
- The plugin: `plugin.yaml`, `__init__.py`, every `*.py` module at the root, `sidecar.mjs`. This includes `uvp_essential.py`, the Essential command (run it yourself; the plugin does not load it, and it downloads nothing).
- Runtime data:
  - `compat_rules.json`, `verified_mappings.json`, `p6_candidate_ledger.json`;
  - `semantics/*.json`;
  - `examples/uvp-routing-policy.json` and `examples/uvp-routing-registry.json`, which `uvp_plugin_router` reads at start-up.
- The sample packages under `examples/` that the README and docs use for offline checks.
- Documentation and evidence that the README links to: `docs/` with `docs/evidence/` and `docs/final-review/`, plus the root `*.md` reports.
- Notices:
  - `LICENSE` (MIT);
  - `docs/evidence/LICENSE-anthropics-knowledge-work-plugins-Apache-2.0.txt` for the upstream excerpts kept in `docs/evidence/`;
  - `docs/final-review/ATTRIBUTION_AND_LICENSE.md`.
- `scripts/` (local maintenance scripts referenced by the docs; none runs at install or load).

Runtime dependencies: the Python standard library and the Hermes host (`hermes_constants`, `plugins.plugin_storage`). The `anthropic` SDK is optional and imported only on the live-proposer path, which is off by default; Node.js is needed only for `sidecar.mjs` and the OpenClaw sample. No dependency is installed with the plugin. Essential uses the Python standard library (3.11 or later); the stock Hermes scanner it calls is read from a Hermes source folder you name, and SkillSpector is optional, never installed by UVP, and run only from an absolute path you give.

Installing UVP installs no third-party skill. The exact file list and blob hashes are given by `git ls-tree -r <candidate SHA>`.
