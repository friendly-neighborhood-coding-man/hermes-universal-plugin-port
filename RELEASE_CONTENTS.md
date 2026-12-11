# UVP 0.9.0 Essential hotfix: what ships

This Git build is based directly on the published v0.9.0 pin `ccd0ad51f390d791db423f9da71e73b4627c30b1` and updates the Essential report and its documentation. The published tag, catalog entry and plugin manifest are unchanged. The snapshot includes no Deeper runner or development tests.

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
