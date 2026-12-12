# OpenCode sessions: native ownership and companion callers

**Beacon tag:** `opc-opencode-sessions`. Related tags: `opc-seat-lifecycle`,
`opc-runtime-code`, `opc-history`. This is current architecture, not a proposed
reaper. The shared three-runtime caller diagram remains
[opc-seat-lifecycle.md](opc-seat-lifecycle.md); this page expands its OpenCode
boundary rather than replacing that diagram.

Native source references below are relative to the version-matched OpenCode
v2.4.2 clone, commit `fc31a485317970bcf6be7b431a9830aaef875731`. Source inspection
does not prove the installed binary's behavior or a measured per-session cost.

## 1. Creation, delivery and observation

```mermaid
flowchart TD
    SH["oc.sh / oc_seat.sh<br/>published source entry"] --> SEAT["oc_seat.py<br/>create_base, cmd_fork, start_dispatch,<br/>start_quick, start_quick_fork, cmd_resume"]
    SH --> LAUNCH["oc_launch._run_launch<br/>reserve row, create, verify, ignite, bind"]
    SH --> STEER["oc_steer.run_opencode<br/>steer or queue, exact message receipt"]
    SEAT --> PACK["oc_pack<br/>park, fork, send, switch model"]
    PACK --> CLIENT["oc_client.py<br/>Basic auth, data unwrap, cursor paging"]
    LAUNCH --> CLIENT
    STEER --> CLIENT
    CLIENT --> CREATE["POST /api/session<br/>persistent ses_ record, explicit model"]
    CLIENT --> FORK["POST /api/session/ID/fork<br/>new record with copied history"]
    CLIENT --> PROMPT["POST /api/session/ID/prompt<br/>admitted msg_ inbox item, not completion"]
    CREATE --> STORE["One OpenCode service / database<br/>127.0.0.1:4096"]
    FORK --> STORE
    PROMPT --> INBOX["Native inbox<br/>steer: next step; queue: next turn<br/>resume false: no wake"]
    INBOX --> RUN["RunCoordinator / Execution<br/>one owned execution fiber per session key"]
    RUN --> MODEL["Model request / tools"]
    MODEL --> PROXY["Payload proxy :4097<br/>except direct provider routes such as xAI"]
    PROXY --> PROVIDER["Provider"]
    RUN --> ACTIVE["GET /api/session/active<br/>process-local owned executions"]
    RUN --> EVENTS["Typed execution events and idle message<br/>succeeded / failed / interrupted"]
    EVENTS --> STORE
    CLIENT --> READS["GET session, active, inbox, messages<br/>loaded locations and shell registries"]
    READS --> STORE
    ACTIVE --> READS
    READS --> PHASE["oc_seat.wait_phase -> _turn_end<br/>companion lifecycle projection"]
    PHASE --> CALLERS["seat state / info / wait<br/>shared seat_turn callers"]
    STORE --> RECEIPT["prompt_evidence / confirm_prompt<br/>exact msg_ in inbox or paged history"]
    RECEIPT --> STEER
    RECEIPT --> LAUNCH
```

Fresh quick workers use the common quick-worker location. `start_quick` waits for
that location's Workflowy MCP, records a caller-chosen session ID and first
message ID before creation, then sends that same input. `start_dispatch` creates
a top-level session at the default location. Harness parent/conductor/socket
relationships are metadata; they need not be native `parentID` relationships.
`create_base` parks one manifest conversation through `oc_pack.warm` and records
only its handle-to-session mapping in `packages/seatbases.json`.

`resume` sends another turn to the same session after context and foreground-idle
checks; a program Conductor's `oc_launch --resume` instead allocates a successor
registry row and session. Neither is session deletion. Moving a closed registry
row into Workflowy history also does not archive or delete its OpenCode record.

## 2. Native facts versus companion phase words

```mermaid
flowchart TD
    GET["GET session and active inventory"] --> BAD{"Read failed?"}
    BAD -->|"404"| GONE["companion gone"]
    BAD -->|"other error"| UNKNOWN["unknown"]
    BAD -->|"readable"| ARCH{"time.archived set?"}
    ARCH -->|"yes, before checking active"| GONE
    ARCH -->|"no"| ACTIVE{"ID in active map?"}
    ACTIVE -->|"yes"| RUNNING["running"]
    ACTIVE -->|"no"| INBOX{"Inbox nonempty?"}
    INBOX -->|"yes"| RUNNING
    INBOX -->|"no"| EMPTY{"No messages?"}
    EMPTY -->|"created less than 120 s ago"| START["starting"]
    EMPTY -->|"older unsent record"| ATTENTION["attention"]
    EMPTY -->|"has messages"| IDLE{"Newest message type is idle?"}
    IDLE -->|"no"| RUNNING
    IDLE -->|"yes"| SHELL{"Own running background shell?"}
    SHELL -->|"registry unreadable"| UNKNOWN
    SHELL -->|"yes"| WAITING["waiting"]
    SHELL -->|"no"| WATCH{"Owned Switchboard watches?"}
    WATCH -->|"yes"| WAITING
    WATCH -->|"no or watch read failed"| ERROR{"Recorded newest-turn error?"}
    ERROR -->|"yes"| ATTENTION
    ERROR -->|"no"| DONE["done: this observed turn, not deleted"]
```

This is the existing `oc_seat.wait_phase` / `_turn_end` order, including its
limitations. In particular, **native archive is not native death**: setting
`time.archived` neither interrupts execution nor deletes the conversation.
The current adapter nevertheless returns `gone` before inspecting an active
archived session. An unavailable Switchboard watch read is treated as zero
watches, unlike the shell-registry read, which becomes `unknown`.

| Native surface | Exact fact | What it does not establish |
|---|---|---|
| `GET /api/session/active` | `{data: {ID: {type: "running"}}}`; this server process owns that execution, including stopping/settlement windows | Absence is idle here, not deletion or no background work |
| `GET /api/session/ID` | Existing `Session.Info`, or typed `SessionNotFoundError` / 404 | A timeout, filtered list omission or missing active key is not gone |
| `Session.Info.outcome` | Last completed execution: `succeeded`, `failed`, `interrupted` | A previous outcome does not describe a newly running execution |
| `time.busy`, `time.idle` | Last start and last completed end; old idle survives a new start | Not a coherent replacement for the owned-execution inventory |
| `time.archived` | Persistent archive timestamp | No process, tool, transport or location teardown |
| History message `type: "idle"` | Typed closing message with `outcome` and optional `error` | Not an authored Result, no-future-wake guarantee or reaping permission |
| Inbox item `id` | Accepted prompt; same ID moves into session-scoped history | Acceptance or delivery is not execution success |
| Experimental session wait / 204 | No execution currently owned by this process after settlement | No-background-job or no-child-work certificate |

Native lifecycle event types are `session.created`, `session.archived`,
`session.unarchived`, `session.deleted`, `session.execution.started`,
`session.execution.succeeded`, `session.execution.failed` and
`session.execution.interrupted`. The last has `data.reason`; failed has
`data.error`; execution events identify `data.sessionID`, not a separate public
execution ID. Durable envelopes carry aggregate sequence/version. `session.step.streamed`
is a lower-level provider/flush boundary, independent of tool settlement.

`GET /api/event` is a volatile SSE stream with `server.connected` and 15 s
heartbeats: disconnects can lose events. The experimental session log accepts
an exclusive `after` sequence and `follow`, but retained event payloads depend on
the server's event-persistence configuration; the inspected default is off.
Neither reconnect replay nor historical deletion-event retention is assumed.

`oc_status` reduces every active entry to the harness word `busy`. `wait_phase`
adds `starting`, `waiting`, `attention`, `gone` and `unknown`; `_turn_end` adds
recorded error interpretation without matching error prose. `done` remains a
companion turn verdict, not a native permanent conversation state. `do_wait`
starts after 3 s, sleeps 5 s between laps, and takes one extra lap after a
waiting-to-ended transition. Each idle lap can page the entire transcript;
request duration adds to that cadence. Numeric returns are 0 done, 2 still
live, 4 attention, 5 unknown and 9 handed over; gone is a separate error exit.

An `interrupted` outcome alone does not make `_turn_error` return an error:
it needs an assistant/idle error body, while `failed` has a fallback error.
Manager-fork collection additionally treats an interrupted outcome or missing
final text as attention. The older launch/resume/send admission readers still
use the narrower `oc_status` foreground inventory, not the full shell/watch
verdict; some of those paths discard its coverage flag. These are existing
differences between callers, not new state definitions or implementation fixes.

## 3. Identity, transport and service replacement

```mermaid
flowchart LR
    NATIVE["Native request<br/>actual session and prepared call"] --> RELAY["Relay._forward<br/>one handler / exchange / upstream attempts"]
    AFFINITY["ChatGPT session-id<br/>parent, else fork source, else self"] --> RELAY
    RELAY -->|"unchanged affinity header"| UP["Provider<br/>pre-byte status retry only"]
    UP --> RELAY
    RELAY -->|"flush bytes first"| OC["OpenCode model consumer"]
    RELAY -.->|"scalar facts and forwarded chunks"| OBS["Off-path ObservationStore<br/>native identity join and usage"]
    OBS --> STATUS["GET /_proxy/status<br/>published retry / relay / coverage facts"]
    NATIVE -.->|"shared plugin subscriber"| OBS
    STATUS --> INFO["info / wait / boom diagnostics<br/>not lifecycle authority"]
    RESTART["restart_oc_server.sh<br/>opencode_server.main"] --> PROBE["Private candidate service"]
    PROBE --> ACT{"Mode"}
    ACT -->|"activate"| RELOAD["Install; reload only changed config<br/>no service or proxy replacement"]
    ACT -->|"warm"| WARM["Check running genuine Managers<br/>keep proxy; request PTY handoff"]
    ACT -->|"guarded"| GUARD["Check all active executions<br/>restart proxy; request PTY handoff"]
    WARM --> STOP["Exact old service stop<br/>SIGTERM / wait, no escalation"]
    GUARD --> STOP
    STOP --> BOOT["Settings, handoff ticket, service start<br/>native suspended-turn recovery"]
    BOOT --> READY["HTTP, plugin source and MCP readiness<br/>then strand sweep"]
```

Actual proxy attribution is `x-opencode-session-id`; cache-affinity `session-id`
is separately preserved and may name another conversation. Private observation
metadata adds prepared-call, native-epoch and plugin-generation identities.
Exchange and upstream-attempt IDs prevent concurrent calls sharing one session
from overwriting each other's retry facts.

The proxy retries before forwarding response bytes, normally up to 10 retries
with 5 s exponential waits capped at 300 s; Retry-After can reach 900 s.
Provider-specific classifications/budgets can pass refusals sooner. It checks
downstream disconnection during backoff. Once streaming starts it does not
retry a partly forwarded response. Relay EOF, flushed terminator, provider
return, native step closure and native execution closure are separate facts.
The observer owns none of model response completion.

Proxy warm replacement transfers the same listener descriptor and accept queue;
old generations drain admitted handlers/backoffs and their finite observer FIFO
without a deadline. A new listener alone does not prove predecessor exit,
native catch-up or reclaimed RAM. See
[server-lifecycle.md](../server-lifecycle.md) and
[opc-runtime-code.md](opc-runtime-code.md) for replacement details.
The proxy's route, retry-budget and refusal policy lives in
`config/transport_routes.json` (`transport-routes/1`) and its wire contract in
`config/proxy_wire_contract.json` (`proxy-wire-contract/1`), both read through
`scripts/transport_routes.py` and, for the plugins, `plugins/companion-schema.ts`;
see [opc-proxy-plugins.md](opc-proxy-plugins.md).

OpenCode restart preserves the persistent conversation store. Native execution
claims survive shutdown/crash and managed boot can resume suspended turns with
up to 10 durable attempts. This is not exactly-once external execution.
PTY handoff can retain shells across process replacement; without it, the strand
sweep notifies owners whose background completion wake was lost. `--activate`
can temporarily rebuild MCP catalogs, but is not conversation reaping.

## 4. Resource and retention owners

| Owner | Allocations / data | Release boundary |
|---|---|---|
| Owned execution | Coordinator map entry, fiber, completion deferred, model/tool work | Settlement; a late wake may immediately create another execution |
| Persistent session | SQLite metadata, messages, parts, inbox, instruction state, blob references | Native DELETE; archive alone retains them |
| Session model transport | Per-session state and potentially reusable channel | Explicit session close/delete or enclosing service scope; age rotation is checked on later exchanges |
| Canonical location | Shared MCP, plugins, watchers and services; healthy location graph has infinite idle TTL in inspected source | Location invalidation/disposal, not simply an idle/deleted session |
| Local / remote MCP | Location connection, or optional configured cross-location pool; local transport may spawn a process group | Transport scope / last pool holder; not inherently one process per session |
| Shell jobs | Daemon-owned commands can outlive a foreground execution | Job completion/cancellation; DELETE cancels the session's jobs |
| Proxy exchange | Handler thread, buffered request, sockets, retry state; off-path queued observation bytes | Exchange end and later observer retirement/retention rules |

The ordinary database is `~/.local/share/opencode/opencode.db` (WAL); database
path and XDG overrides can change it. Session rows are in `session_v2`,
`session_message`, `session_part`, `session_inbox` and related tables. Native
DELETE interrupts, waits, cancels jobs, closes model transport, clears session
environment and deletes the parent aggregate before recursively deleting native
children. Shared location services are not invalidated by that operation.
Blobs are released only when unreferenced. Logical deletion does not VACUUM or
promise a smaller database file.

Harness state also lives in `packages/seatbases.json`, native session metadata,
the first-input receipt files and Manager-fork receipts under
`~/.local/state/opencode-companion/`. Conversation capture/trimming belongs to
`oc_history` and its `opc-history` slice: the maintained
[session-history.md](../session-history.md) describes the archive database,
monthly backups, verified full originals and trim eligibility before native
DELETE. Routine seat wait, resume and Conductor handoff do not perform that trim.

Proxy state lives under `~/.local/state/opencode-payload-proxy/`; usage and
native observation files are under `~/.local/state/opencode-companion/`.
Request-summary log rotation does not bound usage files, raw dumps or unresolved
observation obligations. Native observation collection is restart-scoped and
coverage-qualified, not an idle-session collector.

There is no defensible fixed RAM/process/storage cost per OpenCode session from
source alone. Measure persistent history size, unique loaded locations, MCP
connections/processes, retained model channels, live shell jobs, proxy drainers
and observer queue bytes separately. Session count is not process count.

## Source entry points

- Companion: `scripts/oc_client.py`; `scripts/oc_seat.py`; `scripts/oc_pack.py`;
  `scripts/oc_launch.py`; `scripts/oc_steer.py`; `scripts/opencode_server.py`;
  `scripts/restart_oc_server.sh`; `proxy/oc_payload_proxy.py`.
- Native protocol/schema: `packages/protocol/src/groups/session.ts`,
  `packages/protocol/src/groups/event.ts`, `packages/schema/src/session.ts`,
  `packages/schema/src/session-event.ts`.
- Native owners: `packages/core/src/session.ts`,
  `session/run-coordinator.ts`, `session/execution.ts`,
  `session/execution/restart.ts`, `session/projector.ts`,
  `session/model-transport.ts`, `instance.ts`, `location-services.ts`,
  `mcp/index.ts`, `mcp/pool.ts`, `job.ts`, `bus.ts`, `session/sql.ts`.
- Server: `packages/server/src/handlers/session.ts`, `handlers/event.ts`,
  `routes.ts`, `process.ts`; database placement:
  `packages/cli/src/database-path.ts`, `server-process.ts`.
