# opencode-companion

Home repository for Dan's **OpenCode migration artifacts** — the code that makes OpenCode
the daily-driver agent harness (replacing the TypingMind + Chrome-extension stack).

Born from the OpenCode Investigation (Workflowy, Sept 2026):
baton `[ap:S732RC]` · task `[ap:9ZTJ2Y]` · plugin-hook finding `[ap:GJPLZX]` ·
design thesis `[ap:4W964T]`.

## Scope

| Dir | What lives here |
|---|---|
| `companion/` | The **standalone Transcription Control companion** — a peer client of the OpenCode server API (`http://localhost:4096`): hotkey submit (`session.prompt`), session-following (SSE `/event` + plugin markers), Refine context mirroring (`GET /session/:id/message`). Design thesis: `[ap:4W964T]`. |
| `plugins/` | **OpenCode TypeScript plugins**: the session-marker plugin (emits "user prompted session X" to the companion) and, later, the mutation layer (Kimi/Moonshot grammar normalization, cache TTL, etc.) via `session.hook("context")` / `http.request`. Reference: `[ap:GJPLZX]`, mutation inventory `[ap:V85CTU]`. |
| `scripts/` | Verification / spike scripts against OpenCode v1.18.29 (WSL2) — endpoint shapes, SSE payloads, TUI behavior with API-injected prompts. |
| `docs/` | Working notes. **Canonical documentation lives in Workflowy** (🔥🔥🔥 OpenCode DEPLOYMENT dock `[ap:333HYL]`, 🚀 Extension Migration dock). |

## What does NOT live here

- **TypingMind extensions** (payload interceptor `prompt-caching-header-fix.js` + Transcription
  Control `deepgram-typingmind-extension.js`): source at
  `E:\__daniel347x\__NotesDir\__Example NotesDir\--TypingMind\Projects - All\Projects - Individual\TODO\`,
  distributed via `daniel347x/typingmind_extension` (GitHub Pages). These are the *migration
  source*, read-only references for this repo.
- **Workflowy MCP tooling**: `workflowy-nexus-mcp-tools` (separate, open-source).
- **LLM Relay** (transport-only dedup proxy): **standalone repo** at
  `E:\__daniel347x\__Dan_Root\__repos\llm-relay` (extracted from the `typingmind_extension`
  repo Sept 2026 — the relay is harness-agnostic transport infra, not part of the extension
  distribution). Spec: `[ap:LGDT9Y]` · dock: 🔀 LLM Relay.

## Current state

- **API surface verified live** (v1.18.30): hotkey submit and session awareness are both solvable
  with plain HTTP against the OpenCode server — see `docs/api-verification-findings.md`.
  Probe tooling: `scripts/inspect_openapi.py`, `scripts/probe_server.py`.

## Environment

- OpenCode v1.18.30 (self-updated from 1.18.29) in WSL2 (`~/.opencode/bin/opencode`); server on `localhost:4096`.
- Workflowy MCP already connected through the Windows **broker domain**
  (one broker on `:8765`, `WORKFLOWY_BROKER_DIAL_HOST=172.18.176.1`, shared token) — see `[ap:333HYL]`.
- Terminal: WezTerm (Windows) → WSL.
