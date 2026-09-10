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
| 2 | TUI renders API-injected prompt live | ✅ **PROVEN** with TUI attached (see live-test section below) |
| 3 | Server-visible focused-session signal | ✅ **DEFINITIVE: manual TUI navigation emits NOTHING on the bus** (clean 45 s capture: heartbeats only, stream provably alive). Typing IS loudly visible (`message.updated` + `session.status busy` + deltas, all carrying sessionID). **Design locked: widget-as-switcher (inverted control) primary + prompt-event heuristic fallback.** |
| 4 | `opencode web` proxied page observability | ⏸ Deferred — lower priority now: Mode A/B cover TUI; web/desktop need only Mode B (direct API) |

## Live TUI-attached verification (2026-09-10 evening, two-person test with Dan)

**CRITICAL operational discovery:** plain `opencode` runs its server **in-process with NO HTTP
listener** — external control is impossible against it. The controllable topology is:

```
opencode serve --port 4096          # headless, launched FROM the project dir (/home/daniel347x)
opencode attach http://127.0.0.1:4096   # TUI attaches to the shared server
```

Sessions/storage are shared via SQLite (`~/.local/share/opencode/opencode.db`) across ALL server
processes — a session created in one server appears in another's `GET /session` list — but the
event bus and the TUI control channel are **per-process**. Injecting into the wrong server lands
in the DB silently (visible on reopen, never live). Daily-driver implication: keep ONE headless
server running (systemd user unit candidate) and always attach TUIs to it.

**Proven end-to-end with the TUI attached (session `ses_f72b07ae4ffe...`, created remotely):**

| Step | Call | Observed |
|---|---|---|
| Remote session creation | `POST /session {}` | 200, session in shared DB |
| TUI navigated to it | `POST /tui/select-session` | Dan's TUI silently switched view |
| Transcript injection, free | `POST /session/{sid}/message` `noReply:true` | Rendered live; 0 tokens; no generation |
| Input-box typing | `POST /tui/append-prompt` | Text appeared in the TUI input, unsubmitted (side effect: also copies to clipboard + toast) |
| Human Enter on typed text | — | Agent answered in-session |
| **Fully remote submit** | `POST /tui/submit-prompt` | Agent received + replied `SUBMIT-OK` — no human, no DOM |
| Manual navigation watch | `GET /event` 45 s | **Nothing** — 5 heartbeats only |
| Human typing watch | `GET /event` | Full lifecycle visible: `message.updated`, `session.status busy/idle`, `message.part.delta` streams |

Tooling used (all in this repo): `scripts/oc.py` (list/events/send/history/tui-append/tui-select/
tui-submit/abort CLI), `scripts/live_test.sh`, `scripts/live_test2.sh` (coordinated sequences).

## Session titling, metadata & child-session visibility (2026-09-10, live-verified)

- **Set/rename a session title:** `PATCH /session/{sessionID}` with body
  `{"title": "...", "metadata": {...}, "permission": {...}, "time": {"archived": <num>}}`
  (all fields optional; verified live: renamed a session to `7c3fa91b - [Subagent loop test]` —
  Dan's 8-hex TypingMind convention; the TUI picker updated live via the event stream, no refresh).
- **`metadata` (free-form object) is the replacement for the `tm_session_names` localStorage
  hack:** the companion can mint the 8-hex ID, set the title as `<8hex> - [Name]`, and store
  structured data (AP-IDs, role, program state) server-side, visible to every surface.
- **Auto-titling exists:** after a real first exchange the server titles the session itself
  (observed: "Trivial test with subagent", "Greeting"). API-created sessions stay
  `New session - <ISO timestamp>` until titled or exchanged.
- **Child (subagent) sessions are HIDDEN from the TUI session picker by design** — they carry
  `parentID`. Enumerate via `GET /session/{sessionID}/children` (includes their token/cost
  accounting). `scripts/session_admin.py all` flags CHILD rows in the global list.
- Tooling: `scripts/session_admin.py` (show / rename / all / spec modes).

## Web UI + CORS findings (2026-09-10, live v1.18.30)

- **The server serves the web UI itself.** `GET http://127.0.0.1:4096/` returns the OpenCode web
  app (the "SPA HTML fallthrough" seen on bad POST routes IS the web UI index). The `opencode web`
  command is merely `Server.listen()` + open-browser (source: `cli/cmd/web.ts`) — with a headless
  server already running, **just open http://127.0.0.1:4096 in a browser**; do NOT run
  `opencode web` (it spawns a second server → second event bus, the exact failure mode of the
  first live-test round). NOTE: this supersedes [ap:ZXANC1]/[ap:0L3G7E]'s "web UI proxied from
  app.opencode.ai" — at v1.18.30 assets are served locally (an `--mdns`/network mode exists).
- **CORS is wide open:** the server reflects ANY `Origin` (tested `http://localhost:5173` →
  `Access-Control-Allow-Origin: http://localhost:5173`, preflight allows GET/HEAD/PUT/PATCH/POST/
  DELETE). A plain browser page on any localhost origin can use the full API + SSE — the widget
  needs NO extension packaging and NO proxy for Q4; question #4 is effectively MOOT for the
  local-server topology.
- Workspace routing also accepts an `x-opencode-directory` header (per `web.ts` comment), not
  just `?directory=` query.

## Server instance note

Headless `opencode serve --port 4096` (pid may vary) runs in WSL, launched from
`/home/daniel347x` (default instance matters — see gotcha 4a). Log: `/tmp/opencode-serve.log`.
Kill: `pkill -f "opencode serve"`. Dan's TUI attaches via `opencode attach http://127.0.0.1:4096`.

## Gotcha 4a — server launch directory becomes the default instance

A `opencode serve` launched from an odd cwd stamps that cwd as sessions' `directory` and makes it
the default workspace-routing instance. Launch the headless server from the real project/home dir.
