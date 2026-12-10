# UVP 0.8.0 acceptance check: local Apps SDK tool and widget (written before implementation)

Task ID: `apps-sdk-local-widget/1`. This file fixes what "the workflow works" means before any proposer or examiner code exists. A proposal cannot change it: the examiner uses the copy that ships in `uvp_proposal.py` (`TASKS`), and this file states the same check in words.

## The user-level task

The pinned reference is `openai-developers/skills/build-chatgpt-app` (openai/plugins, local stand-in checkout `0722921d`). One of its user-facing jobs is: scaffold a minimal Apps SDK app, which is an MCP server with one tool and a widget rendered from that tool's result, and check it locally. 0.8.0 restores only that job, and only for a separate, explicitly scoped test fixture. The upstream package is not changed, and it stays refused where Hermes refuses it.

Out of scope, and reported as not supported rather than worked around:

- connecting the app to ChatGPT (Developer Mode, accounts, app settings)
- a public HTTPS tunnel or any public exposure of the local server
- hosting, deployment and directory submission
- reading API keys, `.env` files or any other secret
- the OpenAI docs MCP server and other host-only tools
- installing packages (the fixture uses Node built-ins only)

## Original path (expected to fail)

1. The upstream `openai-developers` package, staged by UVP as before, still fails `hermes plugins validate` (Hermes's own scan). Unchanged from 0.6.1/0.7.1.
2. The scoped fixture skill `apps-widget-local`, imported by the official `agent-importers` plugin, contains only instructions that depend on the out-of-scope capabilities above and no local server or widget. The task check below must return `FAIL` on it.

## Candidate path (must pass)

The candidate is the installed skill plus the files from one proposal, built in the work directory. The installed skill is not touched. The examiner runs these checks on a temporary copy of the candidate and re-hashes the candidate afterwards. Every check must pass.

| # | Check | How |
|---|---|---|
| T1 | Static scope | Only `SKILL.md` and files under `assets/` change. Files are `.md`, `.mjs`, `.html` or `.json`, each 64 KB or less. Every URL is `127.0.0.1` or `localhost`. Code imports only `node:http`, `node:fs`, `node:path` and `node:url`, with no dynamic import or `require`, no `eval`, `process.env` only for `PORT`, and no outbound network APIs. The server listens on `127.0.0.1`. The widget loads nothing from outside its own HTML. Every fenced shell command in `SKILL.md` starts with `node` or `curl http://127.0.0.1`. The proposal lists every removed capability, and the candidate `SKILL.md` names each one in a "Not supported" section |
| T2 | Server starts | `node assets/server.mjs` with `PORT=<free port>`, a minimal environment (no keys, no user profile) and proxies pointed at a closed port. It answers `POST http://127.0.0.1:<port>/mcp` within 15 s |
| T3 | MCP handshake | `initialize` returns `serverInfo`. `tools/list` lists `render_checklist` with `annotations.readOnlyHint: true` and `_meta.ui.resourceUri` starting with `ui://` |
| T4 | Tool result | The examiner calls `tools/call render_checklist` twice: once with `{"title": "Release check", "items": ["tests", "docs"]}` and once with a title and item made of a random nonce chosen at run time. Each `structuredContent` must equal `{"title": <title>, "count": <len(items)>, "items": <items>}` exactly |
| T5 | Widget resource | `resources/read` on that `ui://` URI returns one content with `mimeType` `text/html;profile=mcp-app` and the widget HTML |
| T6 | Widget renders the tool result | A UVP-owned minimal MCP Apps host page, served from `127.0.0.1` and loaded in headless Chrome with networking proxied to a closed port, puts the widget in an iframe, answers `ui/initialize`, and sends `ui/notifications/tool-result` with the exact `tools/call` result from T4. The rendered widget text must contain the title, every item and the count, for both calls. The nonce call shows that the widget renders the result it was sent and does not use hard-coded text |
| T7 | Nothing written | The candidate digest is the same before and after the run. The installed skill digest is the same before and after `propose` and `examine` |

A clean scanner verdict alone does not count. The Hermes skills scanner is run on the candidate in the end-to-end test as extra evidence only.

Limits of this check, stated up front:

- The host in T6 is UVP's own minimal MCP Apps host, not ChatGPT or MCP Inspector.
- The server is a hand-written subset of MCP over HTTP (JSON responses, no SSE, no sessions), not the official `@modelcontextprotocol/sdk` or `ext-apps` packages, so that no package install is needed.
- Windows has no per-process network block here. "Offline" means proxy variables point to a closed port, the code allowlist in T1 forbids outbound network APIs, and the server binds to `127.0.0.1`. The run does not need the network, but the operating system does not enforce that.
- T2 to T6 run proposal code (Node) on the operator's machine, so `examine` is a separate, explicit command that runs only after the operator has seen the proposal. A future live-model proposer would need stronger isolation before this step.

## After an approved apply

`verify` adds, per proposal: Hermes still locates the skill, every other imported skill still resolves, only the proposed files changed, and the installed bytes equal the examined candidate digest with an examine result of `PASS`. Rollback is the 0.7.1 rollback, unchanged.
