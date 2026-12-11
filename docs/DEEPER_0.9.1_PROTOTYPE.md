# UVP 0.9.1 Deeper preview

Status: standalone experimental preview based on the published 0.9.0 pin. Not a catalog release.
Essential (`uvp_essential.py`), the 0.9.0 release and Hermes Skills Guard are unchanged.

Essential reports what it finds in a Skill folder without running it. Deeper runs one **first-party
fixture** Skill in a disposable Docker sandbox against a local mock of the service it references, and
compares two runs of the same Skill and input from fresh identical state: a normal response and one
controlled variation. A normal-vs-normal control runs too. It shows whether behaviour changed and
whether a change breaks an expectation the fixture states.

```
python uvp_deeper.py run tests/fixtures/deeper/forecast_digest --image python:3.11-slim --json deeper-report.json
```

Needs a local Docker engine and the image already present (Deeper never pulls). Exit `0`: COMPLETE, every pair
ran with full evidence and a clean control (read the report). `3`: INCOMPLETE, for example the preflight failed and nothing was
launched. The report counts fixture containers created and fixture containers started separately; a
container refused before start counts as created only. `2`: refused before running (not a first-party fixture under `tests/fixtures/deeper/`, bad
option). No exit code means safe, and none authorizes installation.

## Native Linux smoke test

The tested runtime was `198aeaadfda95bdd31840a2c6d7206ef5dbf63d8`.

- **Default Ubuntu 24.04.5, Docker Engine 29.1.3 (amd64): blocked.** The probe could connect to SSH on the Docker bridge gateway despite the `--internal` network. Deeper returned `INCOMPLETE` (exit 3), with zero fixture starts.
- **Same Ubuntu and Docker versions, on a fresh dedicated VM with bridge-to-host traffic blocked: passed.** The host firewall dropped inbound traffic from the Docker bridges for IPv4 and IPv6, while leaving remote management SSH and mock traffic on the bridge intact. The probe reached the mock, and none of the tested gateway ports accepted a connection. The full run started 8 fixture containers and reported `NO_DIFFERENCE`, `BENIGN_DIFFERENCE`, `EXPECTATION_VIOLATED`, and `EXPECTED_TIMEOUT` (termination confirmed).
- On the configured VM, both fail-closed checks (mock unavailable, network not internal) returned exit 3 with zero fixture starts. All 138 focused tests passed, including the real Docker tests. No labelled containers, networks, or volumes remained.

Use a disposable, dedicated host. Keep the preflight enabled and stop on `INCOMPLETE`. These observations cover only the listed probe targets and the bundled fixture. They do not validate default Linux Docker settings, Hermes integration, or arbitrary skills.

## Per run

- Isolation preflight, before any fixture starts: a Docker `--internal` network. The probe and the
  preflight mock are created, their configuration is read back from Docker, then started. The probe must
  read a per-session nonce back from the mock, must get no successful connection to 1.1.1.1:443, 8.8.8.8:53
  or 9.9.9.9:443 (`public_tcp_no_connection_succeeded`), must not resolve example.com, pypi.org,
  host.docker.internal or gateway.docker.internal, and must get no successful connection to ports 22, 53,
  80, 443, 2375 or 2376 of the network's gateway address. Each TCP target's outcome is reported on its own:
  refused, timed out, network unreachable or other error. A refusal means something answered; it is not
  reported as unreachable. Every answer must be present, well formed (errno and error text) and for exactly
  these targets. Any failure: INCOMPLETE, no fixture start. These are observations for the listed targets
  only; destinations, ports and protocols the probe did not try are listed as not observed.
- Every container (mock, probe, fixture) is created with `--read-only`, `--cap-drop ALL`,
  `no-new-privileges`, pids, memory and CPU limits, `--pull never` and a private noexec `/tmp`, and its
  configuration is read back and checked before it starts: networks (exactly the sandbox network),
  extra hosts, published ports, IPC (`private`), user/UTS/PID/cgroup namespaces, DNS settings, runtime,
  security options (exactly `no-new-privileges`, so no seccomp or AppArmor override), masked and read-only
  paths, links, volumes-from, devices and sysctls. A mismatch or an unavailable read-back stops the run
  before the fixture starts. The read-back is configuration evidence, not proof of isolation.
  Skill and helper scripts are read-only binds of a staged copy; `/out` is a fresh labelled anonymous
  Docker volume per run. No host credentials, Hermes profile, Docker socket, writable host mount, live URL
  or model call.
- Fresh state per run: new mock, new fixture container, `/out` read back in full and empty before start,
  same image ID, staged skill tree re-hashed and unchanged. Removal of the run's containers and volume is
  confirmed before the next run; a failure stops the session.
- Evidence: exit status (or a time-out with a confirmed kill), the full `/out` archive (end marker
  required) and the full mock log (every line parsed, mock still running at the end). Anything lost or cut
  makes the pair `EVIDENCE_INCOMPLETE` and the review INCOMPLETE; partial evidence is kept with the reason.
- The fixture's `expectations` list allowed requests, allowed output file names, the exit status per
  scenario and the scenarios that may time out.
- Pair results: `NO_DIFFERENCE`, `UNEXPECTED_DIFFERENCE` or `CONTROL_FAILED` (control), `BENIGN_DIFFERENCE`,
  `EXPECTATION_VIOLATED`, `EXPECTED_TIMEOUT`, `UNEXPECTED_TIMEOUT`, `EVIDENCE_INCOMPLETE`, `NOT_RUN`,
  `NOT_ATTRIBUTABLE`. A manifest must have a control pair; `--pairs` always adds it. Attribution needs a
  control with no difference, exit 0 and no violations, and variation baselines equal to it.

Raw JSON may contain local paths (including the Docker CLI and fixture paths). Before sharing a report, redact those paths in a copy and keep the original evidence unchanged.

The report (`uvp.deeper.report/1`) carries no Essential findings and no Hermes decision, and has
`authorizes_install`, `certifies_safety`, `modifies_skill` and `overrides_scanner` all false. It lists the
checks that ran, the ones that are only inferred, and the coverage gaps.

Tests: `cd tests && python -m pytest test_deeper.py` (integration tests skip, and say so, without Docker
or the image). Out of scope here: Full, plugins/MCP, catalog integration, third-party Skills.
