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
