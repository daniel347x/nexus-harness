# Payload proxy (`proxy_exchanges`, H3) and kept OpenCode TypeScript plugins

**Beacon tags:** `opc-proxy-plugins`, `opc-runtime-compat`.
**Related diagrams:** [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [usage store](opc-usage-store.md) (`opc-usage-store`), [delete guard](opc-delete-guard.md) (`opc-delete-guard`), [relay series](opc-relay-series.md) (`opc-relay-series`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against `d2/part2` source (`scripts/engine/proxy/{schema,store}.py`, `proxy/oc_payload_proxy.py`, `proxy/stream_observation.py`, `proxy/raw_argument_recorder.py`, `plugins/*.ts`, `scripts/opencode_server.py`, `scripts/systemd/oc-opencode-restart.{service,timer}`; `H3`, `H4`, `A3`/`A4`, `O11` `plugins/delete-guard.ts` N-3 & `call_id` rebuild, locked `O21` `[ap:2D2Q2D]` / Desk D-899 rev 1 clean `OPENCODE_SESSION_ID` env forwarding on `runScopedJSON` + `runon-safeguard.ts` + `delete-guard.ts`, `[ap:95BZJ7]`, `[ap:HAOAN5]`, and `[ap:CDRNX9]` keeping run-on safeguard applied); updated for `[ap:OTCZEW]` rev 4 Split A (`plugins/context-status.ts` reading `Room.session(live=True)` `data.live_context` on OpenCode with aligned `config/seat_roles.toml` roles, standing handover wording, and `last_turn_outcome` display), Split B (adding process-singleton `plugins/turn-failure-notice.ts` as the 11th active companion plugin), and locked `[ap:7VG0E5]` rev 2 (`[ap:3DT500]`, lock `[ap:RJDWX3]`: `plugins/turn-failure-notice.ts` captures `Plugin.load` `Effect.context()` on `attach` and restores via `Effect.updateContext` in `startFeed`, binds observer identity to `pluginDir` with minimal `retire()` takeover, logs via `Effect.logError`, and projects terminal-aware 4-field `turn_failure_observer` status on `opencode-companion.source/status`). Source publication and `--activate` live reload remain separate.

OpenCode routes outbound provider calls through one local payload proxy (`oc-payload-proxy.service`, `:4097`, declared as `job:oc-payload-proxy` in `config/field_ownership.toml`) and loads a minimal set of Effect-native TypeScript plugins under `plugins/`. Per-attempt wire billing and upstream HTTP/stream outcomes commit directly into `engine.sqlite3` `proxy_exchanges` (`Store.write("proxy")`). Removed crash-protocol extras (`[ap:95BZJ7]`), per-call login-note plugins (`[ap:HAOAN5]`), and legacy retired-conductor guards do not exist; `plugins/runon-safeguard.ts` stays intact (`[ap:CDRNX9]`).

## 1. H3 payload proxy (`proxy_exchanges`), stream observation, and kept OpenCode plugins (`O11` · `H4`)

```mermaid
flowchart TB
    subgraph OC["OpenCode Server (:4096 · oc-opencode-restart.{service,timer} H4) & Kept TypeScript Plugins"]
        P_GUARD["Guard & Safety Plugins (Effect-native execute.before via plugins/index.ts runScopedJSON + opencodeSessionEnv)<br/>runon-safeguard.ts (kept [ap:CDRNX9], O21 [ap:2D2Q2D]: runon_detector.py + config/runon-vocabulary.json;<br/>reads model once from ctx.session.context; emits repair_status + --key call_id + clean OPENCODE_SESSION_ID -> oc_runon_alert.py)<br/>delete-guard.ts (O11 + O21 [ap:2D2Q2D]: gatherSessionChain + call_id + clean OPENCODE_SESSION_ID -> oc_delete_guard.py bridge -> Tool.Error + I-3 notice)<br/>relay-leg-guard.ts (I-15 Room.session_chain on literal bash kill PID/PGID)"]
        P_CS["plugins/context-status.ts (Split A · 1 door: oc.sh room session SID --json)<br/>OpenCode: reads data.live_context (zero direct HTTP · missing -> honest NOT KNOWN)<br/>Non-OpenCode: stored flat cols · target: arg > context_target > exact-ids context_profiles.json<br/>aligned config/seat_roles.toml roles · standing HANDOFF (oc.sh standing hand-over) · failed last_turn_outcome"]
        P_CTX["Other Runtime & Prompt Plugins<br/>tool-output-stub.ts · mcp-fetch-timeout.ts · command-memory-cap.ts<br/>anthropic-cache-role.ts · readable-prose.ts · openai-usage-tap.ts<br/>turn-failure-notice.ts (Split B · process singleton Bus session.execution.failed -> O21 oc.sh room report-turn-failure)<br/>source-context.ts · companion-schema.ts"]
    end

    subgraph PROXY["Payload Proxy · oc-payload-proxy.service (:4097 · H3)"]
        PX["proxy/oc_payload_proxy.py<br/>strips inbound credential headers · allocates unique e-<uuid4> exchange_id<br/>prompt-cache control · 429 backoff · upstream forward"]
        OBS["proxy/stream_observation.py<br/>observes SSE / streaming responses -> stream_outcome & response_model"]
        RAW["proxy/raw_argument_recorder.py<br/>wire-level tool argument capture"]
    end

    subgraph STORE["engine.sqlite3 · proxy module (v1) + Room (I-4 · 131 public methods)"]
        PS["engine/proxy/store.py · ProxyStore (Store.write('proxy'))<br/>record_forwarded: strict plain INSERT state='forwarded'<br/>complete_exchange: CAS -> 'completed' (http_status, response_model, stream_outcome)<br/>fail_exchange: CAS -> 'failed' (error_type)<br/>retention: fail-closed proxy_exchange_retention_days pruned by job:oc-engine-retention"]
        TBL[("proxy_exchanges (13 cols · 3 proxy_* indexes)<br/>exchange_id · session_id · route · requested_model · response_model<br/>wire_account_id · wire_account_kind (chatgpt_account_id | opencode_credential_id)<br/>state (forwarded | completed | failed) · http_status · stream_outcome ·<br/>error_type · forwarded_at · ended_at")]
        ROOM["Room.proxy_exchanges · Room.proxy_exchanges_by_account<br/>consumed by usage_db_login.py & usage_db_refusals.py"]
        ROOM_LIVE["engine/room.py · same Room.session(live=True) & Room.opencode_live_context (Context revision 5)<br/>off-snapshot: n=10 assistant + optional n=1 idle; executed model → exact oc_session → validated current location.directory<br/>only oc_models(directory=directory), native string unchanged; existing positive input/context rule<br/>input + cache.read + cache.write; same JSON and partial tokens/model/time on unavailable denominator<br/>current Location is not historical assistant attribution; independent last_turn_outcome and notice emission<br/>no stored Location/context copy, fallback or plugin reader; bulk gains zero per-session context HTTP"]
    end

    P_CS -- "oc.sh room session --json" --> ROOM_LIVE
    P_CTX --> PX
    PX --> OBS
    PX -. "optional wire capture" .-> RAW
    PX --> PS --> TBL --> ROOM
```

### 1a. `plugins/turn-failure-notice.ts` load, reload takeover, and handoff lifecycle (`[ap:7VG0E5]` rev 2 · `[ap:3DT500]`)

```mermaid
flowchart TB
    LOAD["Plugin.load (Location.Service stripped · Logger.CurrentLoggers kept)<br/>effectTurnFailureNotice(ctx) captures loadContext = Effect.context()"]
    CHECK{"globalThis[OBSERVER_KEY]<br/>same pluginDir and not retired?"}
    REUSE["Reuse observer · owners.set(token, {ctx, options, loadContext})"]
    NEW["Create observer(pluginDir) · publish globalThis[OBSERVER_KEY]<br/>attach(ctx) -> startFeed in Plugin.load<br/>if old?.retire: yield* old.retire() (pre-fix old lacks retire -> Tolerated)"]
    FEED["startFeed: Effect.forkDetach(consume.pipe(Effect.updateContext(() => entry.loadContext)))<br/>Bus.local sees Option.none() -> process-wide best-effort session.execution.failed<br/>Effect.onExit maintains state: observing | stream_ended | stream_error | retired<br/>bridge/stream errors -> Effect.logError (opencode.log) + last_error"]
    DETACH["Scope.close finalizer -> observer.detach(token)<br/>if non-active (incl. retired): remove token only<br/>else interrupt prevFiber -> next owner startFeed(next.loadContext) or clear global key"]
    BRIDGE["runScopedJSON + opencodeSessionEnv(sessionID)<br/>-> oc.sh room report-turn-failure --json -> messages.emit_turn_failure_notice (idempotent key)"]
    RPC["opencode-companion.source/status RPC (plugins/index.ts)<br/>turn_failure_observer: {state, plugin_dir, owner_count, last_error} | null"]

    LOAD --> CHECK
    CHECK -->|"yes"| REUSE
    CHECK -->|"no"| NEW
    NEW --> FEED
    REUSE -. "on active owner detach" .-> DETACH --> FEED
    FEED --> BRIDGE
    FEED -. "read-only in-memory projection" .-> RPC
```

## 2. Kept vs. deleted plugins and proxy invariants (Split A + Split B)

- **Kept plugins (`plugins/`):** `index.ts` (shared `runScopedJSON` with optional `env` forwarding + `opencodeSessionEnv` single-identity helper, detached process group, zero local subprocess deadlines; registers all 11 active companion plugins matching `opencode_server.COMPANION_EXPECTED_PLUGIN_IDS` and projects `turn_failure_observer` alongside `openai_observer` on `opencode-companion.source/status`), `runon-safeguard.ts` (rebuilt stateless Workflowy write guard, explicitly not cut `[ap:CDRNX9]`, emitting `repair_status`, `--key <call_id>`, and clean `OPENCODE_SESSION_ID` env under locked O21 `[ap:2D2Q2D]`), `delete-guard.ts` (`O11` + `O21` `[ap:2D2Q2D]`: `gatherSessionChain` + `call_id` + clean `OPENCODE_SESSION_ID` env + N-3 `Room.delete_guard_mode`), `turn-failure-notice.ts` (`[ap:OTCZEW]` rev 4 Split B + `[ap:7VG0E5]` rev 2 `[ap:3DT500]`: process-singleton `Symbol.for("opencode-companion.turn-failure-notice.observer")` subscribing strictly to volatile local Bus `session.execution.failed` with 256-entry FIFO dedup and invoking `oc.sh room report-turn-failure --json` via `runScopedJSON` + `opencodeSessionEnv(sessionID)` as immediate best-effort with zero auto-close; captures `Plugin.load` `Effect.context()` on `attach` and restores it via `Effect.updateContext` in `startFeed` so `Scope.close` handoffs stay process-wide under `Bus.local()`, binds observer identity to `pluginDir` with minimal `retire()` takeover on overlapping reloads, logs bridge/stream failures via `Effect.logError`, and projects terminal-aware 4-field `getTurnFailureObserverStatus()` `{ state, plugin_dir, owner_count, last_error }` maintained by `Effect.onExit`; volatile handoff gaps tolerated), `relay-leg-guard.ts`, `context-status.ts` (Split A: one-door `oc.sh room session --json`, reads `data.live_context` on OpenCode with honest `NOT KNOWN` when omitted for mixed-version safety and `room_door_malformed` on malformed payloads, aligned 1-to-1 with `config/seat_roles.toml`, standing `oc.sh standing hand-over` wording, failed `last_turn_outcome` display, zero profile `window` ceiling on OpenCode), `mcp-fetch-timeout.ts`, `openai-usage-tap.ts`, `readable-prose.ts`, `tool-output-stub.ts`, `command-memory-cap.ts`, `anthropic-cache-role.ts`, `companion-schema.ts`, `source-context.ts`.
- **Deleted plugins:** `billing-identity.ts` (replaced by H3 `proxy_exchanges`; zero per-call non-ChatGPT login-note JSONL `[ap:HAOAN5]`) and `retired-conductor-guard.ts`.
- **Proxy invariants (`scripts/engine/proxy/{schema,store}.py`):** `wire_account_id` and `wire_account_kind` are paired `NULL` or both non-null (`chatgpt_account_id` | `opencode_credential_id`); `state='completed'` requires `http_status` + `stream_outcome` (`normal_end` | `read_error` | `write_error` | `unknown`); `state='failed'` requires `error_type`; `ended_at` is `NULL` iff `state='forwarded'`; zero proxy crash-protocol side tables (`[ap:95BZJ7]`).
