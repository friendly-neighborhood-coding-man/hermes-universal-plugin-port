# Security policy

**Status:** Experimental pre-release, no stable or security-supported release yet.

## Testing warning

Hermes `plugins doctor` may import and execute plugin code. Setting `HERMES_HOME` to a throwaway directory isolates the data profile, **not** the operating system.

Review generated adapters and independently verify an external digest immediately before running code. SHA-256 is an integrity check **not an authenticated release signature**. Approved commands still need explicit permission boundaries. Never promote self-reported evidence to verified runtime parity.

Avoid real Hermes profiles, production secrets, privileged tools or remote write actions for compatibility experiments.

## v0.6.0 Catalog controls

Registered source tools require permission from Hermes before reading local files or contacting GitHub. Staging requires a second choice for the source fingerprint and writes under the active profile's plugin data. Tool calls without a choice surface fail closed. `probe-local` is for offline inspection on a Hermes-reported CLI or TUI surface. Generic local gateway sessions, including the Hermes 1.0.0 classic CLI, do not qualify.

URL launch, resume, OpenClaw inspection, and portable installation require a verified local Hermes CLI or TUI. URL launch and resume ask about GitHub access and possible model charges. OpenClaw runs unsandboxed after its separate source-specific approval. File snapshots bind the package bytes supplied to staging or inspection. They do not constrain Node's other host access or eliminate filesystem races with another local writer.

The Catalog release keeps foreign role previews and historical evidence as static data. The [historical source archive](docs/HISTORICAL_RESEARCH.md) preserves live delegation, isolation and private-API research drivers outside the installable Catalog tree. Profile settings, job state, preferences, staging and receipts are scoped to the active profile. The optional arXiv request uses an explicit per-profile opt-in and fresh local approval.

## Reporting

Use GitHub's private **Report a vulnerability** security-advisory workflow if enabled. Otherwise open a public issue with only minimal non-exploitable information requesting a private contact channel. Do not publish secrets or sensitive exploit payloads in public issues.
