# UVP v0.9.1: what ships

This tree includes the Python Essential reviewer and its reporting hotfix. Essential TS is a separate download, and Deeper is not shipped.

## Inherited UVP 0.8.0 packaging notes

The installable tree is this commit. Hermes's Git installer clones it at the pinned SHA, and its install scan reads every file except `.git`, caches and virtual environments.

## Not in the installable tree (kept in the source commit)
The source commit, the parent of the commit that added this file on `release/0.8.0-rc`, holds the full development tree. Two folders are not shipped:

| Folder | Why it is development-only |
|---|---|
| `tests/` | Offline unit tests, frozen acceptance fixtures and Hermes E2E harness tests. No runtime module reads them. The reviewed proposal fixture is recognised by its digest and per-file SHA-256 (`uvp_proposal.REVIEWED_FIXTURES`), not by its path. The folder also holds third-party skill copies used as test fixtures, and their license files (`tests/fixtures/args_instr/licenses/`); both stay together in the source commit. Fixtures deliberately contain hostile strings. |
| `.github/` | CI workflow and issue templates for the source repository. |

One development helper depends on `tests/`: `semantic_review.verify_candidate_in_temp`, reached only from `semantic_review_cli.py`, runs `unittest` discovery in `tests/`. In the installable tree it finds no tests. Run it from the source commit.

## What ships
- The plugin: `plugin.yaml`, `__init__.py`, every `*.py` module at the root, `sidecar.mjs`.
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

Runtime dependencies: the Python standard library and the Hermes host (`hermes_constants`, `plugins.plugin_storage`). The `anthropic` SDK is optional and imported only on the live-proposer path, which is off by default; Node.js is needed only for `sidecar.mjs` and the OpenClaw sample. No dependency is installed with the plugin.

Installing UVP installs no third-party skill. The exact file list and blob hashes are given by `git ls-tree -r <candidate SHA>`.
