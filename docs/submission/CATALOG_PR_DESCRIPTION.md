# Catalog submission overview

The existing Catalog PR adds the community entry for Universal Plugin Port v0.6.0. Use the external publication package for the exact candidate pin, pinned README URL, and candidate-specific verification.

## Capabilities

UVP inspects Claude Code/Cowork, Codex, and OpenClaw packages, reports unsupported host capabilities, and stages a reviewable package. The standalone guided workflow preserves original Skill bytes and applies deterministic mappings backed by recorded evidence. Model-proposed edits remain separate from installed Skills until reviewed and approved. Cross-host semantic equivalence remains unestablished.

Hermes registers `port_probe`, `port_fetch`, `port_stage`, and `uvp_route`, plus the `/universal-port` and `/uvp` commands. The plugin registers zero hooks and zero middleware. Live delegation is outside the release surface. Static role previews and historical evidence remain available.

## Permissions and effects

- Registered tools get fresh approval via `ctx.ask_choice()` before reading a local source or fetching a named public GitHub URL. Staging has a second approval for the source fingerprint and uses a verified snapshot. The registered tools use fixed destinations under `plugin_data_dir('universal-plugin-port')`.
- A local CLI or TUI operator can inspect a local package with `probe-local`. URL launch and resume use a verified local surface from `ctx.session_surface()` and fresh approval for the named GitHub source and possible model charges. Job state is isolated by active Hermes profile.
- OpenClaw inspection requires separate local approval for the repository, commit, entry file, and source fingerprint, and executes unsandboxed JavaScript through Node. Install requires a separate local confirmed command, copies an eligible validated portable package to the active profile, and leaves it disabled.
- P6 patch commands show the full operator-selected stage path, which can be outside plugin data. Their choices disclose a bounded model call or a staged file edit, respectively. Preferences and new arXiv receipts use the active profile's plugin data. Legacy preferences remain a read-only fallback and historical receipts stay in place.
- The arXiv slash command requires boolean `arxiv_enabled` in the active plugin's profile settings through `ctx.get_config()`, a local CLI or TUI, a request digest, and fresh approval for one bounded GET. The environment variable from the older implementation has no effect.
- UVP stores no credentials and has no telemetry or self-updater. The [historical source archive](../HISTORICAL_RESEARCH.md) preserves the research harnesses and private-API diagnostics separately from the installable tree. The external verification record reports the scanner results for the exact pin.

## Historical evidence

The pinned Anthropic product-management pilot staged eight Skills, and 14 source files matched the upstream Git blobs. Deterministic mappings covered seven Skills with zero model calls. Earlier disposable v0.22.7 runs exercised namespaced slash usage and local resource access. The three-Skill research, PRD, and roadmap artifacts are historical functional evidence. [Recorded run](../P6_14_CLEAN_HOME_E2E.md) · [Review ledger](../final-review/FINAL_REVIEW_LEDGER.md)
