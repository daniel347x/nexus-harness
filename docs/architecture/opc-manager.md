# Manager launch, conversation and sub-session architecture

Beacon topics: `opc-manager`, with the existing `opc-pane`, `opc-rows`,
`opc-claude-seats`, `opc-seat-lifecycle`, `opc-conversation`, `opc-history`
and `opc-memory` topics for their deeper concerns.

This diagram describes the combined Host, CLI and App implementation. The
public native Manager self-fork entry uses current-invocation evidence from the
existing Host call owner. The one supervisor contains separate existing runtime owners.
A host execution ID is not a native conversation ID. Stored conversation
projection is not live observation or permission to wake a conversation.

```mermaid
flowchart TD
    UI["Desktop and phone: New Manager or new sub-session"]
    Route["Handler._claude_launch_route"]
    Launch["claude_launch.launch_manager: UUID, name and typed Manager number"]
    Prompt["compose_manager_prompt → prompt_composer.compose('claude_manager'):<br/>shared Manager doctrine and Claude-native slots"]
    NeonPrompt["compose_agy_manager_prompt → prompt_composer.compose('agy_manager'):<br/>same doctrine, Antigravity-native slots"]
    CC["Claude host: Manager, cc-UUID"]
    OC["OpenCodeManagers: Manager, ses_ID"]
    Native["Antigravity Runtime: Manager or worker, agy-UUID"]
    ACP["Existing ACP owner: launch, send, resume and native fork"]
    ClaudeControl["Claude Host.dispatch<br/>send, receipt and reconnect"]
    Store["Store: committed native rows, input receipts and execution facts"]
    Rows["agy_reads.events_page / tool_step_read: stored native conversation pages and selected tool bodies; identity, status and committed output fixed; call enrichment may differ on a later read"]
    NativeReduce["reduce_antigravity: one stored-prefix reducer and witness"]
    Memory["Manager memory and Desk: exact L1 words, L3 prose and conversation feed"]
    History["History capture, sweep, export and rebuild: native live copy kept"]
    HistoryView["HistoryArchive: existing read-only viewer and permanent item keys"]
    Bridge["ClaudeList and ClaudeFacade: shared host bridge"]
    View["Existing conversation rows and desktop or phone presenter"]
    Identity["oc_managers: discovery, typed Manager identity and primary"]
    Steer["oc_steer: Manager routing and shared send engines"]
    Door["Engine Door and Inbox reply reader"]
    Bells["Manager doorbell identity and handover"]
    Fork["start_manager_fork: caller proof, result, packet and bell"]
    CCFork["Existing Claude native fork"]
    OCFork["Existing OpenCode Manager fork"]
    UIFork["Manager asks to fork its own conversation"]
    Call["Runtime.pre_tool and bound fork_call: current invocation, original shell words"]
    Cut["snapshot_fork_provenance: qualified delivery inside the committed prefix"]
    Unknown["Child-local required unresolved delivery: never manufactured as delivered"]

    UI --> Route --> Launch --> Prompt --> CC
    Launch --> NeonPrompt --> Native
    UI --> OC
    CC --> Bridge --> View
    OC --> View
    CC --> Identity
    OC --> Identity
    Identity --> Steer
    Identity --> Door
    Identity --> Bells
    UIFork --> Call --> Fork
    Fork --> CCFork
    Fork --> OCFork
    Native --> ACP --> Store
    Store --> Rows
    Rows --> NativeReduce
    NativeReduce --> Memory
    NativeReduce --> History --> HistoryView
    Rows --> Bridge
    Native --> Identity
    View -->|"Explicit idle Send or same-execution reconnect"| Bridge
    Bridge -->|"Antigravity send, receipt and resume operations"| ACP
    Bridge -->|"Claude Send, receipt and reconnect"| ClaudeControl
    ClaudeControl -->|"NativeSession.send and Host.reconnect"| CC
    Fork -->|"Existing native fork operation"| ACP
    Store --> Cut
    Cut -->|"Proved parent delivery stays provenance-only"| ACP
    Cut -->|"Unproved, compacted or lost continuity"| Unknown
```

Manager prompts are single-sourced: `agents/prompts/manager.md` (plus `manager_gpt/`) is
assembled by `prompt_composer` through the `claude_manager`, `agy_manager` and
`opencode_manager*` profiles in `config/prompt_slots.toml`, and
`agent_catalog.render_opencode_agent_md` renders the OpenCode bodies for installation.
`config/agents.toml` owns all 146 agent definitions; `config/models.json` owns model
choices and capabilities, including the browser's `GET /api/app/metadata` `models` projection.
See [opc-agents-prompts.md](opc-agents-prompts.md).

## Owners and interfaces

- The host owns native execution, durable input identity, process generations,
  receipt reconciliation and native fork or resume. Antigravity already uses
  this host and its existing ACP owner. It is not an OpenCode session.
- The App's host bridge owns opaque browsing and Send handles. Its conversation
  projection feeds the existing row contract and presenters. A browser selects
  a conversation; only an explicit Send reconnects a sleeping Manager.
- `SessionNames` and immutable launch labels carry a typed Manager number.
  Display names do not grant Manager authority.
- `oc_managers` discovers Managers and supplies caller identity and primary
  selection. Steers, the Engine Door, Inbox replies and Desk delivery consume
  those identities through their existing delivery owners. Native Manager steers
  automatically use the existing `agy_queue` wait and typed busy retry, including
  direct-primary and delivery-table at-once notices. At once bypasses Inbox
  batching; it does not inject into an active ACP turn. The existing `--max`
  deadline still reports an unsent message explicitly if the turn does not end.
- The Manager self-fork entry owns its call proof, result page, inherited-read
  packet and one doorbell. That doorbell requires a leading receipt AP-ID and a
  populated `Programs:` block, allowing restated narrative without route or worker
  metadata. A zero-tool native Manager fork gets one stable-receipt continuation,
  followed by that same input on re-arm, never a replayed launch; a second plan-only
  stop is needs attention. Native fork transport remains the runtime's job.

## Integrated connections and remaining proof

The existing App launch picker and host bridge now carry native Manager
identity. Antigravity accepts a Manager role and exposes stored
conversation pages alongside its existing feed, receipts, turn reply readback,
idle-only Send and native fork/resume. The App retains ownership of opaque
authority, permanent item keys and the existing semantic row contract.

Typed `agy-` Manager discovery, explicit routing, doorbell identity, Inbox reply
readback and the one Engine Door adapter use the existing native paths. A
Manager fork remains a worker with scoped relay authority, never another
primary or standing holder. Permanent live session keys, including sidebar
stars, use `antigravity:agy-<host UUID>` without adding History ingestion.

The public Manager self-fork command binds execution, generation, native
conversation and current native call through an invocation-only environment
binding. The Host retains immutable original arguments separately from rewritten
arguments; the existing matcher checks those original title and kind words.
The existing per-Manager lock claims a generation and call once before native
fork. Final PostToolUse or a completed native update ends call authority, not
initial non-daemon background return. Older identical commands and a generation
binding alone are not current-call proof. One official-native carriage check
established foreground and background overwrite behavior before this extension.
No wrapper file, process registry, timestamp rule or foreground-only restriction
is introduced.

At the fork cut, historical delivery, current residency and fresh child delivery
are separate facts. An uncommitted native frontier keeps the parent's observation
pending; it does not revoke an already proved consuming invocation inside the
same intact prefix and context epoch. The existing snapshot owner records that
qualified parent delivery as provenance only, without re-injection or a fabricated
child delivery receipt. Genuine unknown, incomplete, compacted, in-flight and
lost-continuity cases remain child-local required unresolved records. The child's
own task still needs its actual delivery, Result and clean lifecycle settlement.

The combined branch is not production activation or live acceptance. Guarded
Host and App activation and the bounded addressed Manager proof remain separate
obligations; source-map refresh belongs to the program Conductor.

The essentials extension shares one `reduce_antigravity` over the Host's stored
conversation classifier between live Desk/memory readers and History capture.
Only explicit native user inputs and planner prose become turns; existing sender,
scripted-input and Reply classification still decides Dan's L1 words. The exact
native UUID refs and clocks survive archive export and rebuild. The existing
History viewer reads Neon through its shared host-shaped lane, with no live Send
authority. Native originals and restore remain unimplemented, so Neon is
explicitly trim-exempt. No interrupt, ACP mid-turn injection or model-switch
engine is added.

## Native conversation projection

The stored Host projection (`agy_reads.events_page` and `agy_reads.tool_step_read`,
served on the core or on Reader query workers via `reader.NEON_READER_OPERATIONS`)
supplies one call per committed tool step to the existing App grammar and
selected-call snapshot seam, and folds positively identified `BEGIN TOOL RESULT DATA`
chunks cleanly in the Manager App on both desktop and `/m`.

```mermaid
flowchart TD
    NativeLog["Antigravity transcript_full.jsonl: planner content, thinking and tool_calls; GENERIC tool steps; explicit and SDK user rows"]
    Observe["Transcript.observe: the one admitter of a complete contiguous prefix; unchanged"]
    Normalized["Store native entries + agy_event_order: kept order by conversation and step"]
    HookEvidence["Retained tool hooks: PreToolUse and PostToolUse payloads with generation, conversationId, stepIdx, toolCall and journal cursor"]
    Retained["Retained results: identity fields, completion_cursor and immutable original.bin with SHA-256"]
    Mutable["Mutable observations: call records, result state, residency and proof"]
    Evidence["agy_reads._step_evidence: operation-local maps by conversation, step and generation"]
    StepCall["agy_reads._step_call: one call per GENERIC/MODEL tool step; id agy-step-N fixed; name and canonical PreToolUse input from agreeing first-source-generation hooks; output committed or typed SHA-256-verified original"]
    Events["agy_reads.events_page v2: kept-order range read; user, planner prose (+ optional DONE usage), tool-step carriers with one call, meta with text; epoch agy-rows/2"]
    ToolStep["agy_reads.tool_step_read: O(1) kept-order identity read of one tool step's call and bodies (8 MiB limit)"]
    Answer["agy_reads.answer: Reader query worker or Host core dispatch; stored-only, admitted while stopping (+ Runtime.health antigravity_events_usage)"]
    State["ClaudeFacade._state / _authority_state -> agy_reads.stored_state: stored state, never wake"]
    AppPage["ClaudeFacade._agy_events: exact Host seq, tail-open walks 1 MiB Host cuts, eventUpdates empty"]
    Frame["agy_delivery_evidence.result_frame: exact whole codec frame predicate"]
    AppRow["ClaudeFacade._agy_event: shared calls with agy-call refs; identified BEGIN TOOL RESULT DATA frames get empty text + toolResults=1"]
    Keys["item_keys.stamp_row: message key by row UUID; call key by row UUID plus agy-step-N"]
    Semantic["conversation_rows.make_row_record + conversation-row.js: toolCarrier for call rows; empty metadata with toolResults>0 folds silently on desktop"]
    Desktop["Desktop Conversation, ToolMailbox and tool-inspector.js (host-agy-stored + antigravity)"]
    Phone["Phone /m Conversation, collapsible tool bars and /api/claude/tool-record (backend antigravity)"]
    AgyCall["ClaudeFacade._agy_call -> witness / snapshot: shared seam for Inspect, /m tool bars, stars and notes"]
    Reduce["oc_history.reduce_antigravity + memory.l1_history: unchanged; prose turns only"]
    CliAgy["oc_agy.events_all / events_tail_until / tool_step: finite epoch-anchored forward/backward host transport (1 retry on epoch flip; A2/A3)"]
    CliProj["oc_claude_view.agy_events_to_messages + agy_messages + conversation: folds result_frame; lazy tool_step (A4 invariant); antigravity: History fallback"]
    CliPeek["oc_peek (run, select_sessions, wait_steer): agy- fast path, lazy tool_step on --grep/--tools io, receipt consumption_step steers"]
    CliSearch["oc_search (agy_sessions, messages): bounded select/changes discovery, zero tool_step on --tools, antigravity: failure keying"]
    CliBoom["Boom readers (oc_view_now.newest_messages/program_detail, oc_view_story, oc_view, oc_view_reports, oc_view_answer, oc_view_run): 3-backend reads & honest errors (A3/A4)"]
    CliTel["oc_telemetry.agy_steps + agy_hook_steps + probe: hooks.bin clocks + exact 4-tuple outputBytes & interval-paired usage (A1) + capability/epoch cache invalidation (A5)"]
    CliInfo["oc_agy.info --tail: turn_reply + events_tail_until wake-up/fallback + honest unavailable (A3)"]

    NativeLog --> Observe --> Normalized
    Normalized --> Events --> Answer
    Normalized --> ToolStep --> Answer
    HookEvidence --> Evidence
    Retained -->|"identity fields only"| Evidence
    Evidence --> StepCall
    StepCall --> Events
    StepCall --> ToolStep
    Answer --> AppPage --> AppRow
    AppPage -. "separate stored state lookup" .-> State
    Frame --> AppRow
    AppRow --> Keys --> Semantic
    Semantic --> Desktop
    Semantic --> Phone
    Desktop -. "Inspect, call stars, note and Reply context" .-> AgyCall
    Phone -. "tool-record and call stars" .-> AgyCall
    AgyCall --> Answer
    AgyCall -. "liveState only" .-> State
    Answer --> Reduce
    Answer --> CliAgy
    Frame --> CliProj
    CliAgy --> CliProj
    CliProj --> CliPeek
    CliProj --> CliSearch
    CliProj --> CliBoom
    CliAgy -->|"events_all (no tool_step)"| CliTel
    CliAgy -->|"turn_reply + events_tail_until"| CliInfo
    Mutable -. "Never selects or supplies a call field" .-> StepCall
```

### Evidence, identity and visibility

- Each first-source `GENERIC` / `MODEL` step owns one carrier row with call id
  `agy-step-<step>` (`DONE`/`RUNNING` -> `stored`; `ERROR`/`INVALID`/`CANCELED` -> `error`;
  else `pending-or-missing`). Nothing folds, splits or renumbers. `agy_event_order`
  preserves first-source ordering, UUID5 row identity and dense `seq`.
- Call identity, committed status and committed output are fixed. Name, input
  and retained-original output are enrichment from agreeing hooks in the
  first-source generation and typed result links. Mutable call and delivery
  observations never supply a field. Planner slots are never matched by name,
  arguments or order; unexecuted requests are not shown.
- Input is canonical original PreToolUse arguments; unproved input stays missing.
  A step without proved hook identity shows `unknown tool` with its committed
  output. A selected retained original is size- and SHA-256-verified; its
  provenance does not assert model receipt.
- `ClaudeFacade.snapshot` emits `backend: 'antigravity'` and `provenance: 'host-agy-stored'`
  so phone `/m` (`m.js::phoneReadTool`) accepts the envelope directly and desktop
  `ToolMailbox.read_record` + `tool-inspector.js::nativeSnapshot` validate the exact
  Neon provenance and backend alongside Claude's.
- The Host retains all metadata text. The App clears the text and sets `toolResults: 1`
  only on a `USER_INPUT` / `SYSTEM_SDK` row positively identified by `result_frame`
  (header reconstruction, native session, byte range, body SHA-256 and end marker);
  `conversation-row.js` folds empty `metadata` rows with `toolResults > 0` silently
  (`.event-silent`, matching Claude Code's tool-result rows) while `/m` hides metadata
  rows and non-frame metadata stays visible.
- `USER_INPUT` / `USER_EXPLICIT` and `PLANNER_RESPONSE` / `MODEL` remain the
  only prose sources for History (`reduce_antigravity`), L1 memory, Refine context
  and rounds (`seen-latest.js`). Epoch `agy-rows/2:<store>:<host UUID>:<order epoch>`
  invalidates old live handles, not permanent keys.
- **CLI readers (U06-L5, `[ap:XARG93]`):** `oc_agy.events_all` / `events_tail_until` /
  `tool_step` and `oc_claude_view.agy_events_to_messages` / `conversation` project the
  same stored `events` v2 rows (plus optional `DONE` `PLANNER_RESPONSE` `usage`
  advertised by `Runtime.health` `antigravity_events_usage: 1`) for `oc.sh peek`,
  `oc.sh search`, the boom readers, `oc.sh telemetry` (exact 4-tuple `outputBytes`,
  hook-bounded interval pairing for `occ`, and capability/epoch cache invalidation),
  and `oc_seat.sh info --tail`, with honest `unavailable` / History fallback and zero
  second native reader or store.
