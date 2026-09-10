# OpenCode Server API — empirical verification findings (v1.18.30)

**Date:** 2026-09-10 · **Method:** live probing of `opencode serve --port 4096` (WSL) + shallow
clone of `anomalyco/opencode` at `/tmp/opencode-src` (route source: `packages/opencode/src/server/routes/instance/httpapi/groups/`).
Companion scripts: `scripts/inspect_openapi.py` (spec dumper), `scripts/probe_server.py` (live probe).
Workflowy: answers verification questions 1–3 of `[ap:4W964T]`; task context `[ap:9ZTJ2Y]`.

**Version note:** installed binary self-updated 1.18.29 → **1.18.30** (deployment doc `[ap:333HYL]` says 1.18.29).

## Headline: BOTH integration features are fully solvable with plain HTTP — no DOM, no plugin required for v1

### Feature 1 — hotkey submit (two modes, both verified live)

**Mode A — drive the TUI like a human (preferred when TUI is the surface):**
```
POST /tui/select-session   {"sessionID": "ses_..."}   -> 200 true   (navigate TUI)
POST /tui/append-prompt    {"text": "..."}            -> 200 true   (type into TUI input box)
POST /tui/submit-prompt                                 -> 200 true   (press Enter)
```
Goes through the TUI's own submit pipeline (Dan's model/agent selection preserved).
Also available: `/tui/clear-prompt`, `/tui/execute-command {command}`, `/tui/open-sessions|models|themes|help`,
`/tui/publish` (toast etc.). All returned `200 true` even with NO TUI attached — commands queue for
the connected client (long-poll channel `GET /tui/control/next` + `POST /tui/control/response`).

**Mode B — direct-to-session, surface-agnostic (works for TUI/web/desktop alike):**
```
POST /session/{sid}/message       {"parts":[{"type":"text","text":"..."}], "noReply": true|false,
                                   "model":{"providerID","modelID"}, "agent", "system", "tools"}
POST /session/{sid}/prompt_async  (same payload; returns 204 immediately)
POST /api/session/{sid}/prompt    {"prompt":{"text":"..."}, "delivery":"steer"|"queue"}   (v2 control-plane surface)
```
Verified: `noReply:true` appends the user message with NO LLM dispatch (free). Without `noReply`,
a real generation starts (probe accidentally dispatched on default model `opencode/big-pickle`;
aborted via `POST /session/{sid}/abort` → 200 true). **Careful: the /api prompt surface dispatched
with no noReply option visible — use the bare surface with `noReply` for append-only operations.**

### Feature 2 — session awareness

- **Session list (picker feed):** `GET /session` → id, slug, title, directory, cost, tokens, timestamps.
  Dan's real sessions live under directory `/home/daniel347x`; API-created ones inherit the server's cwd
  (note: `opencode serve` launched from an odd cwd stamps that as the session `directory`).
- **Event stream:** `GET /event` (SSE, no auth on loopback) — rich, verified live: `server.connected`,
  `session.created`, `session.next.prompted`, `session.next.step.started`, `session.next.reasoning.delta` …
  Event vocabulary includes the full generation lifecycle (`session.next.*`, `session.idle`, `session.error`).
- **Running sessions:** `GET /api/session/active` → `{data: {"^ses...": {type:"running"}}}` — BUSY sessions,
  **not** UI-focused sessions. Empty when idle (verified).
- **Inbound focus detection (TUI → server): NOT FOUND.** No evidence the TUI reports Dan's manual session
  navigation onto the bus; `/tui/control/response` is the reply half of the outbound control channel, not
  telemetry. **Workarounds, in order of preference:**
  1. **Invert control: make the WIDGET the session switcher.** Widget picker → `POST /tui/select-session`
     → the TUI follows the widget; the widget always knows the current session because it chose it.
  2. **Prompt-time detection:** when Dan types in the TUI, `session.next.prompted` fires on `/event` with
     the sessionID → widget switches context slot at first message (one-turn lag).
  3. Live test still owed: TUI attached, watch `/event` while switching sessions manually — settle
     whether ANY navigation signal exists (5-minute two-person test).

### Feature 3 (bonus) — Refine context mirroring

- `GET /session/{sid}/message` → `[{info: Message, parts: Part[]}]` (verified; empty array on fresh session).
  Supports `limit`, `before` cursor. The `/api/` variant wraps as `{data, cursor:{previous,next}}`.
- Combined with `/event` deltas, the widget can keep each session's Refine context slot live with zero
  manual copying — supersedes the TypingMind copy-a-turn workflow entirely.

## Gotchas recorded

1. **Two API surfaces coexist:** bare `/*` (v1, e.g. `/session/...`) and `/api/*` (v2 control-plane,
   `{data:...}` envelopes, effect-style `_tag` errors). The OpenAPI `/doc` lists both; some operations
   exist on only one. Route source of truth: `groups/session.ts` `SessionPaths` (bare paths; note
   `prompt` = `/session/:id/message`, `promptAsync` = `/session/:id/prompt_async`).
2. **Workspace routing:** most instance routes take `?directory=`/`?workspace=` query params
   (`WorkspaceRoutingMiddleware`), but probes worked WITHOUT them for session-ID-addressed routes —
   the earlier SPA-HTML-fallthrough failures were Windows shell quoting mangling the requests, not routing.
3. **Loopback server is unsecured by default:** startup log warns `OPENCODE_SERVER_PASSWORD is not set`.
   Fine on 127.0.0.1; revisit if the server ever binds wider (widget should support the password header).
4. **Default-model dispatch risk:** API prompts without explicit model selection ran on `opencode/big-pickle`.
   Widget submits should either use the TUI mode (Dan's selection) or pass explicit `model`.

## Status of [ap:4W964T] verification questions

| # | Question | Answer |
|---|---|---|
| 1 | Exact endpoint shapes v1.18.x | ✅ Mapped above (live-verified + source-confirmed) |
| 2 | TUI renders API-injected prompt live | ⏳ Needs TUI attached (mechanism sound: TUI consumes same event bus; `/tui/*` queues for it) |
| 3 | Server-visible focused-session signal | ✅ Answered: none inbound — use widget-driven navigation (invert control) or prompt-event heuristic |
| 4 | `opencode web` proxied page observability | ⏸ Deferred — lower priority now: Mode A/B cover TUI; web/desktop need only Mode B (direct API) |

## Server instance note

A headless `opencode serve --port 4096` was left running in WSL (log: `/tmp/opencode-serve.log`).
Kill with `pkill -f "opencode serve"` or reuse for the TUI-attached tests (Q2/Q3 live test).
