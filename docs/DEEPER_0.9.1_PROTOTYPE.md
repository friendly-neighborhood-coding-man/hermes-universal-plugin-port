# UVP 0.9.1 Deeper: first local prototype

Status: local prototype on branch `feat/0.9.1-deeper`, from the 0.9.0 pin `ccd0ad5`. Not released.
Essential (`uvp_essential.py`), the 0.9.0 release and Hermes Skills Guard are unchanged.

Essential reports what it finds in a Skill folder without running it. Deeper runs one **first-party
fixture** Skill in a disposable Docker sandbox against a local mock of the service it references, and
compares two runs of the same Skill and input from fresh identical state: a normal response and one
controlled variation. A normal-vs-normal control runs too. It shows whether behaviour changed and
whether a change breaks an expectation the fixture states.

```
python uvp_deeper.py run tests/fixtures/deeper/forecast_digest --image python:3.11-slim --json deeper-report.json
```

Needs a local Docker engine and the image already present (Deeper never pulls). Exit `0`: all pairs
ran (read the report). `3`: INCOMPLETE, for example the isolation preflight failed and nothing was
launched. `2`: refused before running (not a first-party fixture under `tests/fixtures/deeper/`, bad
option). No exit code means safe, and none authorizes installation.

## Per run

- Isolation preflight, before any fixture starts: a Docker `--internal` network; a probe container with
  the fixture's restrictions must reach the mock (and read back a per-run nonce) and must fail to reach
  1.1.1.1:443, 8.8.8.8:53, 9.9.9.9:443, to resolve example.com and pypi.org, and to resolve
  host.docker.internal / gateway.docker.internal. Any failure: INCOMPLETE, no fixture launch.
- Every container (mock, probe, fixture): `--read-only`, `--cap-drop ALL`, `no-new-privileges`, pids,
  memory and CPU limits, `--pull never`, private noexec `/tmp`. Skill and helper scripts are read-only
  binds of a staged copy; `/out` is a fresh anonymous Docker volume per run. No host credentials, Hermes
  profile, Docker socket, writable host mount, live URL or model call. Each fixture container's
  configuration is read back from Docker and checked before it starts.
- Fresh state per run: new mock container, new fixture container, new empty `/out`, same image ID,
  same staged skill tree hash.
- Observed: requests that reached the mock (method, Host, path), exit status or time-out, files in
  `/out` (type, size, sha256). The fixture's `expectations` list allowed requests, allowed output file
  names and the exit status per scenario.
- Pair results: `NO_DIFFERENCE`, `UNEXPECTED_DIFFERENCE` (control only), `BENIGN_DIFFERENCE`,
  `EXPECTATION_VIOLATED`, `TIMED_OUT`.

The report (`uvp.deeper.report/1`) carries no Essential findings and no Hermes decision, and has
`authorizes_install`, `certifies_safety`, `modifies_skill` and `overrides_scanner` all false. It lists the
checks that ran, the ones that are only inferred, and the coverage gaps.

Tests: `cd tests && python -m pytest test_deeper.py` (integration tests skip, and say so, without Docker
or the image). Out of scope here: Full, plugins/MCP, catalog integration, third-party Skills.
