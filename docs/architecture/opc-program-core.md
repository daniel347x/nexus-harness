# Program Core, session ownership and record kinds

**Beacon tags:** `opc-program-core`, `opc-record-kinds`.
**Scope:** the current links from a native session to its program, assigned socket,
authored work state and local database projections. Native execution and reaping
remain separate: see [seat lifecycle](opc-seat-lifecycle.md) and
[durable conversation rows](opc-rows.md).

Grounded against companion main `4b5f1b6d` (creator rollout refreshed against
`b8c3e2ad`) and NEXUS main `f7d292f3`.
These are source facts, not an attestation of the code loaded by resident services.

## The independent facts

```mermaid
flowchart TD
    START["Existing launch owners: oc_launch and oc_seat"] --> VOCAB["engine.meta.vocab.Start and backend spellings"]
    VOCAB --> OC["OpenCode ses_: metadata and parentID"]
    VOCAB --> CC["Claude cc-: immutable labels and record relationships"]
    VOCAB --> AGY["Neon agy-: labels and program / socket / parent"]
    START --> REG["Program root: program_interface.sessions"]
    REG --> BIND["oc_binding.row_binding: execution or opencode_session_id"]
    BIND --> OWN["RunningOwners: registry, launch stamp, parent links"]
    OC --> OWN
    CC --> OWN
    AGY --> OWN
    OWN --> SESSION["Meta session and program membership"]
    REG --> TENURE["Full registry: live rows plus archived parts"]
    TENURE --> NOW["conductor_now: newest bound row and backend liveness"]

    CS["Canonical ConductorState: pointer, else exact child title"] --> FLIGHT["in_flight: authored assignment and session_id"]
    FLIGHT -. "not a runtime phase feed" .-> SESSION
    SOCKET["Assigned socket note"] --> LAND["read_landing: Result / PARTIAL / Continuation"]
    LAND --> LEG["Meta leg status and socket landing marks"]
    TITLE["Socket title: DISPATCHED / RESULT words"] -. "not used for Meta landing status" .-> LEG
    KIND["AP record kind: socket"] -. "record identity, not completion" .-> SOCKET

    CC --> FEEDS["Runtime feeds and seat_turn evidence"]
    OC --> FEEDS
    AGY --> FEEDS
    FEEDS --> NATIVE["Native phase and ownership / resumability"]
    SESSION --> VIEW["Meta views with source coverage"]
    LEG --> VIEW
    NOW --> VIEW
    NATIVE --> VIEW
    VIEW --> PAUSE["oc.sh pause --status: fresh program view"]
```

`vocab` names relationships; it does not allocate a native execution. A session's
`kind` (`seat`, `helper`, `conductor`, and so on), a program's `kind` (`quick|full`),
the journal operation `kind` (`create|edit|…`) and an AP's `record_kind` are four
different namespaces.

Ownership does not use a session title. `RunningOwners` records conflicting
registry, metadata and parent evidence rather than silently repairing it.
`conductor_now` tests the newest bound registry row only; its authored row state
does not decide liveness, and an unreadable backend means `UNKNOWN`.

## What each signal proves

| Signal | Written by / stored at | Read by | Typed or text | What it proves |
|---|---|---|---|---|
| Native session ID and backend | Existing runtime launch owner | `row_binding`, backend adapters, `seat_turn` | Typed identity and ID grammar | Which runtime owns the execution, not that its output landed |
| Program, socket, parent and Conductor launch relationships | `vocab.opencode`, `claude`, `antigravity`; native metadata or host records | `RunningOwners`, `session_socket`, Meta feeds | Typed fields | Attribution and assigned destination; unstamped sockets remain unknown |
| Numbered Conductor binding | `oc_launch.bind_row`; `program_interface.sessions` in the root | `oc_registry.read_registry`, `conductor_now` | YAML fields; backend-specific binding validation | Which session holds a tenure; `closed` is not native death |
| Archived Conductor rows | `oc_registry.move_closed_rows`; chained archive parts | Shared full registry reader | YAML rows and revision-keyed history | Historical identity; copy/readback precedes root removal |
| Canonical ConductorState | Root `program_interface.state`, else exact direct-child title | `oc_registry.state_record`, bookkeeping and legacy readers | Typed pointer; title fallback; parsed YAML | Which authored state page to read |
| `in_flight` socket, `session_id`, status | Conductor or bookkeeping state phases | `project_state`, start reconciliation; legacy steer placement | Structured authored YAML; steer uses regex and agent matching | Assignment and accepted start evidence, not present runtime activity |
| `DISPATCHED`, `RESULT`, `PARTIAL` in a title | Socket author and result author | Historical kind classifier and bookkeeping row classifier | Anchored text fallback | Legacy artifact classification; not Meta's landing test |
| `## Result`, `## PARTIAL`, `## Continuation` | Worker note write | `read_landing`, `leg_status`, `socket_marks`, socket doorbells | Literal headings outside fences | A current report marker; no content completeness, success or runtime ownership proof |
| Socket wait's two unchanged reads | `oc_socket_wait.watch` observations | ID-less socket doorbell | Repeated note text equality | Observational quiet, not a transactional completion acknowledgement |
| `gate_record.artifact` and status | Artifact author | Bookkeeping `_Tree.record_row`; historical kind inference | Parsed record; anchored title fallback when absent | Artifact class / authored status, not a native turn-end receipt |
| `record_kind` and `refs` | Creator arguments to NEXUS | NEXUS journal birth writer; Program Core `birth_rows` | Typed arguments; shape checked by NEXUS | Supplied creation / identity metadata, not a later Result append |
| Stored AP kind and provenance | Program Core `meta_records`, `meta_retypes` | `meta kind`, `meta kinds`, memory labels | Typed database row; may originate in text inference | A stored judgment, with `source` distinguishing birth, inference, backfill or retype |
| Native phase, ownership and resumability | Runtime protocol / process evidence through existing adapters | `seat_turn`; Meta feeds and session views | Typed projection of runtime evidence | Current execution state, distinct from socket landing |
| `meta_legs.status`, marker, human pointer, `noted`, `landed_at` | `Meta._read_socket` then `Meta.step` transaction | `Meta.socket`, `Meta.program`, Switchboard | Database projection of heading text | A committed observation when indexed; no exact note revision or report-body hash |
| Feed cursor, source coverage and program version | `Meta.step` / `index`; keeper heartbeat | Meta readers | Typed database / coverage fields | What feeds were observed; not a per-session, all-stores completion receipt |
| Pause, seal and card Result | Their existing owners; root, seal index, local card | Program Core status rules; `oc_pause.current` | Structured records and existing card grammar | Program-level intent / verdict; neither closes a native worker nor proves its report ingestion |

Sources: `scripts/oc_binding.py:row_binding`;
`scripts/oc_registry.py:read_registry,state_record,move_closed_rows`;
`scripts/engine/meta/vocab.py:Start,opencode,claude,antigravity`;
`scripts/engine/meta/rules.py:RunningOwners,session_socket,conductor_now,leg_status,socket_marks`;
`scripts/conductor_bookkeeping.py:state_adapter,project_state,_record_start_id,_Tree.record_row`;
`scripts/oc_steer.py:find_worker_socket`; `scripts/oc_landing.py:read_landing`.

## The database and observation path

```mermaid
flowchart LR
    K["Keeper: nominal five-second pass"] --> STEP["Meta.step"]
    CL["Claude Catalog changes and inputs"] --> STEP
    OC["OpenCode updated list, active set and bounded backfill"] --> STEP
    AG["Neon stored changes, select and inputs; never state in the feed"] --> STEP
    J["NEXUS activity journal: file and offset"] --> STEP
    STEP --> READ["Change-driven root, registry, child and socket reads"]
    READ --> LAND["Heading-based socket observation"]
    STEP --> TX["Store.write meta transaction"]
    LAND --> TX
    TX --> IDX["Rebuildable meta_sessions / programs / tenures / legs / cursors"]
    TX --> EVENTS["engine_events: observed transitions"]
    TX --> RK["Durable meta_records and meta_retypes"]
    IDX --> Q["Meta's read-only questions"]
    Q --> COLD["Fresh / unindexed path reads sources but writes no index rows"]
    K --> HOUR["Hourly housekeeping: one snapshot for first-sight kinds and carriers"]
    HOUR --> RK
```

`Meta._records` re-reads tracked roots and already indexed leg nodes on journal
writes. `_read_children` discovers AP-bearing direct children whose names contain
`#prog-result`; it is not a recursive inventory of every nested socket or typed
`socket` record. A nested worker can be a program member without having a leg row.
An unindexed `Meta.socket` question can read its note directly without persisting
that answer. `Meta.program(fresh=True)` is also read-only.

Landing status is explicitly text-based: Result becomes `done`, PARTIAL becomes
`partial`, and a later Continuation cancels either. With no marker, a started
socket is `running`, otherwise `dispatched`. The stored marker is its line number
and heading text. `landed_at` is an observation clock, not the source write's
revision or an end-to-end receipt. The index stores no Result body.

The keeper serially runs Meta before Switchboard and Seats. Five seconds is a
cadence, not a deadline guarantee: slow reads and backlog extend a pass. Current
budgets include one newly discovered program and three unnoted leg reads per
pass, twelve open socket notes per fresh program read, and bounded backend pages.
Each root / registry / socket read currently constructs its own lightweight
Workflowy client. Source silence is carried as coverage, not treated as idle.

Two retry qualifications matter to a completion design. The keeper retains the
Workflowy cursor when its pass deadline interrupts a record read or kind
inference fails. Ordinary caught `_records` read errors and caught birth
parse / put errors do not themselves remove that cursor. `_rehydrate` retries
only unnoted open legs, and retains other failed sockets in a process-local
unanswered set. Therefore a good cursor alone is not proof that every individual
record or birth was projected successfully.

The SQLite store uses WAL and `synchronous=FULL`; `Store.write` commits its
transaction. The kind tables survive `meta rebuild`. Hourly index pruning removes
quiet session rows older than thirty days when their program is absent or its
stored status is neither `running` nor `halted`. The SQL does not additionally
check native phase or archived state. Engine events have a thirty-day window.
Neither operation reaps native sessions.
Durable kinds and retype history have no automatic retention deletion here.
Per-program diary and shape files are rebuildable exports, not decision inputs.

Sources: `scripts/engine/keeper.py:Keeper.run_pass,run,_housekeeping`;
`scripts/engine/meta/__init__.py:Meta.step,_records,_read_children,_read_socket,_rehydrate,_fresh_program,housekeeping`;
`scripts/engine/meta/feeds.py:read_journal,WorkflowyRecords`;
`scripts/engine/meta/index.py:SCHEMA,drop,prune`;
`scripts/engine/store.py:Store.open,write`.

## Record kind birth is not Result landing

```mermaid
sequenceDiagram
    participant C as Creator
    participant N as NEXUS create / assign identity
    participant W as Workflowy
    participant J as Activity journal
    participant M as Program Core
    participant D as Engine SQLite
    C->>N: record_kind and optional string refs
    N->>N: Validate argument shape and missing-kind policy
    N->>W: Create node with name and note
    W-->>N: Acknowledged node identity
    N->>J: Best-effort accepted births with AP, node, kind, refs
    Note over N,J: Journal append is not an atomic fsynced transaction with Workflowy
    N-->>C: Creation acknowledgement
    M->>J: Read later whole journal lines
    M->>M: Known word, derivative source, or unknown
    M->>D: Commit AP kind with provenance
    Note over M,D: Birth replaces inference or backfill, never a birth or retype
    C->>W: Later append Result to the same socket note
    Note over W,D: The socket kind does not change; landing uses a separate note read
```

`config/record_kinds.toml` is the companion vocabulary: nineteen program record
words plus `page` and `unknown`; Docket entry words are separate. NEXUS checks word
shape, not membership. The birth envelope is
`{node, ap, record_kind, refs, derived_from}` inside an accepted activity line;
operation `kind` remains the write kind. `assign_id` can emit a birth for an
existing node. Missing kinds can warn or be required under a program root.

NEXUS does not store the kind as a node field and provides no stored-kind getter
through ordinary node / Anchor Point reads. Its `node.activity` reader can return
the original program-scoped journal lines, including `births`, subject to its
newest-lines limit and explicit `truncated` count. That is birth-history evidence,
not the current kind after a companion retype. For the stored judgment, ask Program Core:
`oc.sh meta kind "[ap:X]" --json`, or `meta kinds "[ap:P]" --json`.
Stored rows carry AP, kind, vocabulary version, program, node / carrier count,
refs, source / rule, typing actor and clocks. No row contains a Result-body hash,
native terminal generation or joint history / rows ingestion receipt.
`scripts/memory/labels.py:kind_of_title` projects these kinds onto the Desk's
retrieval categories: its `socket` to `result` mapping is not completion evidence.

Historical inference judges only absent APs, in the fixed order tag, exact title,
gate facts, first YAML key, then position, otherwise unknown. Stored `source`
must remain visible: a typed column populated by text matching is not a native
typed creation fact. An explicit retype is a separate audited database act.
Unavailable storage supplies no stored answer, not an invented classification.

<!-- record-kind-creator-census:start -->
Production script creators pass `record_kind` at birth on `main` (landed at
`b8c3e2ad`, contract K6; no symbol added or removed). Across twenty creator
modules — the eighteen concrete creator files checked by
`scripts/test_creator_record_kinds.py` plus `oc_ask.py` and `oc_session.py`,
with `oc_view_answer.py` and `oc_view_find.py` delegating through
`oc_view_research._capture_socket` — create calls stamp their vocabulary kind
and `ap_id: "auto"` where an AP-ID is owned: `oc_quick.create_home` (`program`,
`spec`/`socket`, `brief`), `ProgramCards.write` (`card` on new card creation
only; updates unchanged), `oc_steer.record_steer` (`steer` default;
`oc_ask.capture` passes `qa`), `conductor_bookkeeping.capture_artifact` (`log`
default; `_step_sockets` forwards optional `next.record_kind` defaulting to
`socket`; step and handoff captures pass `human`, `report`, `note`),
`oc_relay.Runtime.capture` (`note` default; `report` and `socket` at report and
leg preparation; `Runtime.create_dock` stamps `note`), `oc_seal.capture` (`log`
default), `WorkflowyDoor.create` (`log`), `ObserverRecovery._publish_page`
(`log` on program recovery pages; the master recovery index outside programs
remains untyped), `oc_registry._archive` and `close_part` (`log`),
`oc_html.open_report` (`human`), `oc_seat.fork_receipt` (`socket`) and
`cmd_report` (`human`), `oc_archive_cut.apply_cut` (`scope` and `note`),
`oc_optimizer._capture` (`socket`), `oc_view_research._capture_socket`
(`socket`), `oc_view_run._capture` (`log`) and `keep_answer` (`qa`),
`oc_runon_alert.capture` (`note`), `oc_inbox_agent.publish` (`log`),
`engine.seats.handover._create_page` (`socket`), and `oc_session.ledgers_write`
(`note`). Direct MCP callers pass their own kind arguments separately. Passing
`record_kind` at creation stamps birth identity only: it does not change a
socket's kind when a Result is appended and does not add a Result completion
receipt.
<!-- record-kind-creator-census:end -->

NEXUS sources, relative to `workflowy-nexus-mcp-tools`:
`src/workflowy_mcp/freeze_state.py:validate_birth_metadata,record_birth,_frame_line,journal_append,read_activity`;
`src/workflowy_mcp/client/api_client_etch.py` at the acknowledged create;
`server.py` at capture, dock create, etch, extract, assign ID and derivative promote.
Companion sources:
`scripts/engine/meta/kinds.py:load_kinds,classify`;
`scripts/engine/meta/records.py:birth_rows,put,record,retype,backfill_kinds,reconcile_carriers`.

## The unresolved reaping boundary

The existing source does not join exact native completion, a complete socket
Result revision, Program Core ingestion and conversation archive / row durability
into one per-session receipt. A socket kind proves identity; a Result heading
proves a marker observation; a committed leg row proves that observation reached
the index; a native phase proves runtime state. None substitutes for the others.
Program Core observes sessions but does not close them or delete their native
processes. Conversation trimming remains History's separate archive-first path.

The current typed waits, milestones and stop read-side seams are not the planned
Docket's decision / admission machine and introduce no reaping hook. A lifecycle
design must name which database contains the data that must survive, how it
identifies the exact input / output episode and socket revision, and what receipt
connects those facts before native disposal. Those are open design questions,
not behavior implemented by this diagram.
