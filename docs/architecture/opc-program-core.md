# Program Core, session ownership and record kinds

**Beacon tags:** `opc-program-core`, `opc-record-kinds`, `opc-room-api`.
**Scope:** the current links from a native session to its program, assigned socket,
authored work state and local database projections, and the lifecycle facts Program
Core records about a session (its lifetime class, its claims, its close and its
forgetting). Native execution and reaping remain separate: see
[seat lifecycle](opc-seat-lifecycle.md).

**Current committed Before (`d2/part2` `b39b91edff412b8e1b95f8e52ec2e11e3cdbdae4`, tree
`42aef8e7a5ab37686349bfc4be84aaceb4177b3e`):** Unit 2 2b/2c, Unit 5, and Unit 8 8c replaced the legacy `Meta` /
`seats_tenures` / `prog.bookkeeping` core layer on `d2/part2`:
- **Deleted on `d2/part2`:** `scripts/engine/meta/*` (entire package deleted by Unit 8 8c), legacy
  `scripts/engine/seats/*` (all modules deleted except `seats/__init__.py` and `seats/forks.py`),
  `scripts/engine/prog/bookkeeping.py`, `scripts/engine/prog/bookkeeping_migrate.py`, `scripts/engine/prog/rows.py`,
  and `scripts/engine/prog/migrate.py`. `scripts/engine/prog/store.py` (`ProgRecords`, `prog.records` v3) now owns only
  the seven retained `EXTENDED_KINDS` in single-module `Store.write("prog")` transactions.
- **Built and committed at `b39b91edf`:** `scripts/engine/state/schema.py` (`STATE_SCHEMA`: 4 core tables `programs`,
  `sessions`, `messages`, `cutover`; 95 core managed fact cols + structural `cutover.id`; 18 secondary indexes;
  `SCHEMA_CODE_VERSIONS["state"] = (1, "kept")`), `scripts/engine/identity.py` (`session_identity`, `attested_unit`,
  `load_extension_fillers`) & `scripts/engine/state/__init__.py` (`CoreExtensions`, `BoundFillerContext`,
  `require_executable_filler`, `seal_write_modules` over `config/field_ownership.toml` with `extension_fillers = []`
  and `VALID_EXTENSION_INTERFACES = X1..X10, X12..X15`; `X11` is core), Unit 2 2c core writers in
  `scripts/engine/state/{programs,sessions,messages}.py`, three-value OS process oracle
  `scripts/engine/state/process.py`, and Unit 2 2b strictly read-only `Room` I-4 (`scripts/engine/room.py`).
- **Unimplemented After (not built at `b39b91edf`):** F8 archive tables (`archive_operations`, `archived_programs`,
  etc.) and core hooks `X16` / `X17` do not exist yet. In `programs.reopen`, `lifecycle == 'open'` currently returns a
  no-op before `X12(phase='program_fence')`, and `Store._enforce_writer_floors` inside outermost `Store.write` checks
  all row names against `SCHEMA_CODE_VERSIONS` plus positive `min_writer_version` for `"engine"` and `wanted` modules
  only (see [data map](opc-data-map.md)).

## Current committed Before (`d2/part2` `b39b91edf`): core state writers, `CoreExtensions`, and `Room` I-4

```mermaid
flowchart TD
    subgraph ID_REG["Identity &amp; Static Extension Registry (b39b91edf)"]
        TOML["config/field_ownership.toml<br/>9 non_session_actors (job:* only)<br/>95 static plane='managed' [[fields]] rows<br/>extension_fillers = [] · message_key_families = []"]
        IDENT["engine.identity<br/>session_identity · attested_unit · load_extension_fillers()"]
        EXT["engine.state.CoreExtensions (immutable)<br/>VALID_EXTENSION_INTERFACES = X1..X10, X12..X15 (X11 core; NO X16/X17)<br/>BoundFillerContext.return_waiting · seal_write_modules()"]
        TOML --> IDENT --> EXT
    end

    subgraph CORE_WR["Core Single-Owner Writers (scripts/engine/state/ · NO X16/X17)"]
        PRG_W["programs.py:<br/>birth · declare_kind · promote · set_exclusions · set_pause ·<br/>declare_notes_ap · set_pointers · set_stance ·<br/>seal (seal_write_modules, X6, X7) ·<br/>reopen (open no-op BEFORE X12 program_fence; no X17)"]
        SES_W["sessions.py:<br/>check_caller · holds · owes_work · core X11 ·<br/>pre_effect_start (F1/X1, X12) · start (F1/X1, X11, X12, refusal→X6/X12) ·<br/>seat (5 cases, X11, X12, X6, X2) · stop (Room.marks(keep, tx=tx), X6, X5) ·<br/>request_close (X6) · next_generation (F1/X1, X11; program/socket unchanged) ·<br/>record_process · record_output (X13) · declare_socket (CAS NULL; no hook)"]
        MSG_W["messages.py:<br/>insert_message (X12 ring fence, X14 wake/record, sealed→returned) ·<br/>send_message (called by Mail.send) · carry · notice ·<br/>mark_restored · drop_body · withdraw_waiting · resolve_not_known (F1/X15)"]
    end

    subgraph STORE["engine.sqlite3 (Store.py: 12 kept incl. state:1 &amp; prog.records:3 + 21 retired)"]
        S_TAB[("Core state tables (STATE_SCHEMA; zero F8 tables)<br/>programs (21) · sessions (41, 9 idx) · messages (31, 9 idx) · cutover (id=1)")]
        P_TAB[("Kept subsystems:<br/>prog_records (7 EXTENDED_KINDS) · prog_{boom,cards,reports} ·<br/>mark_* · alloc_* · desk_* · relay_* · seats_fork_* · warm_bases")]
    end

    subgraph READ["Room I-4 Read-Only Authority (scripts/engine/room.py)"]
        ROOM["Room (Store.reader · check_reader_floors on every @_query)<br/>program · program_kind · programs · session · seat · seat_holders ·<br/>open_sessions · session_by_{prefix,label} · sessions_born · session_chain ·<br/>session_owes_work (delegates to state.sessions.owes_work) ·<br/>message* · rings · cutover · trim_facts · marks(tx=)"]
        PROC["engine.state.process.read_process (alive | gone | not known)"]
        PROC -.-> ROOM
    end

    IDENT --> PRG_W & SES_W & MSG_W
    EXT --> PRG_W & SES_W & MSG_W
    PRG_W & SES_W & MSG_W -->|"Store.write('state' | ('alloc','state'))"| S_TAB
    S_TAB & P_TAB --> ROOM
    P_TAB -.->|"in-tx Keep check (stop)"| SES_W
```

---

## Historical pre-Destination-2 baseline (`ef083cd7`) — retained for non-migrated surfaces

*Historical note:* everything below this line was grounded against committed companion `erd/post-flip-train-s1` at
`ef083cd7` (2026-12-10: `origin/main` `a0cbe1d4` plus W3-A, W4-A, W4-B, W4-C, and W1-F3). On `d2/part2` at
`b39b91edf`, `scripts/engine/meta/*`, legacy `scripts/engine/seats/*` (`tenures`, `watch`, `address`, `mirror`, etc.),
and `prog/bookkeeping.py` / `prog/rows.py` have been **deleted** (replaced by `engine/state/*` and `Room` I-4 drawn
above). Keep the sections below strictly as historical reference for unmigrated scripts and record-kind background;
never read them as current `engine/state` reality.

### The independent facts (historical `ef083cd7`)

```mermaid
flowchart TD
    START["Existing launch owners: CLI, Manager App, memory, reports and probes"] --> VOCAB["engine.meta.vocab.Start and backend spellings"]
    SK["session_kinds.toml: one kind registry with stat-keyed reload"] --> VOCAB
    VOCAB --> LC["Registered lifetime_class and accounting_owner stamped at birth"]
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
    LAND --> ATTR["_judge_landing: the landing's episode, named or observed, and the note revision"]
    ATTR --> LEG["Meta leg status: durable meta_leg_landings over the index projection;<br/>episode_settled fences historical NULL inputs until later session/input or Continuation"]
    TITLE["Socket title: DISPATCHED / RESULT words"] -. "not used for Meta landing status" .-> LEG
    KIND["Stored AP record kind: socket"] -->|"finds the leg; never completion"| LEG

    CC --> FEEDS["Runtime feeds and seat_turn evidence"]
    OC --> OBS["opencode.observe: the OpenCode card writer's one decision"]
    OBS --> FEEDS
    AGY --> FEEDS
    FEEDS --> NATIVE["Native phase and ownership / resumability"]
    FEEDS --> ACCEPT["Accepted assigning input only<br/>assignment_at + newest 32 qualifying_assignments"]
    ACCEPT --> WORK["rules.qualifying_optimizer_work<br/>stable sid:input units; support and Tower excluded"]
    OC --> CLOCK["rules.clock_passes<br/>ANALYST.wallclock only; Tower birth/title/history excluded"]
    CC --> CLOCK
    AGY --> CLOCK
    NATIVE --> ASSESS["session_card.assess: 13 orthogonal facts in six groups<br/>LIVE_PHASES is the sole live-phase set<br/>closed structured ReasonObj {code, subtype, detail}; lifecycle_state fails closed on unknown ownership"]
    ASSESS --> LIFE["session_card.lifecycle_state over card/1 (rules.session_state delegates):<br/>starting / open / closed / ended<br/>unknown is a reading, never a stored state"]
    LIFE --> FACTS["session.closed / forgotten / captured, each with a typed decider"]
    LC --> CLAIMS["Meta.claims: tenure, base, watch; admitted False"]
    SESSION --> CLAIMS
    SESSION --> VIEW["Meta views with source coverage<br/>closed END_REASONS (7) and PROBLEM_CODES (9) via problem_obj"]
    LEG --> VIEW
    NOW --> VIEW
    NATIVE --> VIEW
    ASSESS --> VIEW
    VIEW --> ROOM["Room: read-only facade, Store.reader for file opens<br/>closed holder is resumable; silent or unknown card is unknown<br/>programs, program --running, holds (fail-closed), health<br/>policy(P) -> prog_records(program_config) · program_sensitivity -> meta_program_truth · leg -> meta_leg_landings<br/>closed ROOM_ERROR_CODES (10) · HOLD_REFUSAL_CODES (6) · POLICY_ERROR_CODES (6) · RESOLVE_REASON_CODES (22)"]
    WORK --> VIEW
    CLOCK --> VIEW
    ALLOC["alloc_program_policy + alloc_look_state<br/>Allocator sole writer"] --> ROOM
    PROG["engine.sqlite3 prog_records (15 closed kinds)<br/>program_config = sole policy authority · pause until→due_at · seal queue"] --> ROOM
    PROG -->|"rules.pause_now"| PAUSE["oc.sh pause --status: typed prog_records(kind='pause') through rules.pause_now<br/>SQLite-first; Workflowy is a one-way program_pause island"]
    TRUTH["engine.sqlite3 meta_program_truth + meta_leg_landings<br/>(durable, outside meta.index.TABLES: survives oc.sh meta rebuild)<br/>meta.records Step 3: episode_settled only on meta_leg_landings"] --> ROOM
    ROOM --> CLIROOM["oc.sh room: compact questions plus explicit allocator writes<br/>program.work_facts / clock_passes / allocator"]
```

`vocab` names relationships; it does not allocate a native execution. A session's
`kind` (`seat`, `helper`, `conductor`, and so on), its `lifetime_class`, a program's
`kind` (`quick|full`), the journal operation `kind` (`create|edit|…`) and an AP's
`record_kind` are five different namespaces.

`vocab.lifetime_class` resolves the registered kind and rejects a conflicting
explicit class. `config/session_kinds.toml` alone owns kind → class, default
accounting owner, optional row reference and traits; `session_card` owns the five
classes, `oc_stamp.ROWS` owns row codes, and `standing_roles.toml` owns per-role
rows. `session_kinds` reloads on resolved path, nanosecond mtime and size changes.
Every backend stamps the birth class and owner; programs take precedence, then
standing roles, inherited helper/seat-fork owners, and kind defaults. Historical
attribution is read from its stamp, never recomputed from today's catalog.

`manager_fork` remains a job and `conductor_fork` has Conductor lifetime without
becoming the current Conductor. Shared predicates consume registry traits while
retaining historical `"fork"` compatibility. `vocab.class_of` reads the birth
stamp; unknown stays unknown, and the frozen OpenCode Manager fallback handles
legacy/unmanaged rows. Rule C is likewise frozen. Phase A1 changes callers only:
strict launch boundaries and the live synthetic-row witness remain Phase A2.
Meta projects the canonical card's class: Rule C also infers `job` from legacy
typed `kind=seat`, while genuinely unclassified launch facts read `unknown` and
store NULL.

Ownership does not use a session title. `RunningOwners` records conflicting
registry, metadata and parent evidence rather than silently repairing it.
`conductor_now` tests the newest bound registry row only; its authored row state
does not decide liveness, and an unreadable backend means `UNKNOWN`.
`Meta.step` alone stores schema 6 lifecycle state, class and provenance. Its bounded
one-time backfill derives quiet older rows from their stored cards. `Meta.holder_live`
is index-only: starting, open and closed are resumable; ended is not; unread is unknown.
`session_card.assess` is the one pure projection of a `card/1` plus explicit context:
identity, observation, lifecycle, work, collection and diagnostics, with the 13
orthogonal facts kept apart. `session_card.LIVE_PHASES` is the sole live-phase set,
`effective_phase` owns `done` + owned watches → `waiting`, and `rules.session_state`
delegates to `session_card.lifecycle_state`, so an absent unspawned Claude
`launch_failed` at generation 0 without a run directory, or an absent unoccupied
Neon `done`/`attention` card without a native ID, reads `ended` (A1 Fix 1);
`Meta._lifecycle_fix1_reclassify` moves historical `closed` rows once on restart.
Unknown coverage reads `unknown`/`None` throughout, and `socket_occupied` fails closed.
Room keeps legacy `Reading` separate from canonical card phase and lifecycle, and
opens file stores with `Store.reader()` only. It reads Meta facts through Meta and
its index functions, standing tenures and event tails through read-only SQL.
`Room.turns` delegates to `oc_claude_view.conversation`; it adds no second copy reader.
Room adds `programs`, `holds` and `health` to its original ten read-only questions,
and `program` gains `--running`. `Room.sessions(running=True)` selects
`state IN ('starting','open')` with canonical `LIVE_PHASES` (a `starting` session, or
`done` with owned watches, is live; unknown cards and silent feeds are not), and
`Room.program(..., running=True)` applies the same member filter on indexed and fresh
paths. `Room.holds` is fail-closed: `data.ok` is `None` (exit 5) whenever coverage or
holder authority is unknown, and it never falls back to Workflowy registry YAML.
`Room.health` reports the keeper heartbeat, standing-role `holder_gone` versus
`duty_late`, watch backlog and the W1-G close/release slots, strictly read-only
(`ensure()` and host RPC never run). `session_kinds.catalog()` is one immutable catalog
over the single cache; `rules.worked_at` calls it once (0 stats with no members, 1
otherwise). `proc_witness` is the shared stdlib `/proc/<pid>/stat` witness that W1-F2
consumers use; `host.witness` delegates to it too.
`meta.index` step 7 adds `assignment_at`. Only an input the feed read and
`rules.assigns` accepts appends immutable `{input, at, kind, socket}` evidence,
deduplicated by input and capped at the newest 32. Registration alone is not work.
`Meta._program_view` hoists one catalog for both pause and optimizer predicates;
optimizer work is narrower than `worked_at`, retaining accepted implementation
assignments and qualifying non-Manager implementer forks but excluding support.
Room projects the sorted units and explicit complete/partial/unknown coverage.
`rules.clock_passes` is the sole clock/Tower identity projection; a later Tower
never becomes the last clock pass. [Optimizer clock](opc-optimizer-clock.md)
owns cadence and typed local state, not identity or work facts.
`Meta.program(sessions=True)` exposes optional same-snapshot `session_views` while
preserving the legacy member-ID tuple. Room uses these for fresh, cold and History
member pages, so a pruned worker keeps its History metadata and `ended` / `trimmed`
state without another live lookup. Concrete state filters exclude unknown cards
and silent backends, scanning onward to fill each page.
Index-only program reads include the local seal ledger, so seals and reopens are
immediately visible without Workflowy, runtime or History I/O. `room me --fresh`
reads the caller's source; strictly indexed `programs`, `sessions`, `tenures`,
`changes` and `health` reject `--fresh` with `invalid_argument` and exit 2. Turns always
read their source copy.
The paged entity lists default to 20; event changes default to 100
and report retention resets. Explicit larger limits have no ceiling; message bodies
require `body=True` or `--body`. Every answer carries `as_of`, coverage and stale reasons.
K1 projects the full `operator_force_closed` latch onto `card/1`: Send refuses without resume, and Meta reads `ended` / `force_closed` with the latch decider until explicit operator reopen clears it.

**Closed structured codes (H19).** Every machine reason, error and problem is one closed, non-English code, never an English substring or a colon-packed string. `session_card.reason_obj` builds `{'code', 'subtype', 'detail'}` against `SEND_CODES`, `CLOSE_CODES`, `CLOSE_ELIGIBILITY_CODES`, `BLOCK_CODES` and `DIAG_CODES`, and `phase_reason_codes` backs the display `phase_reasons`, so `lifecycle_state` can fail closed on unknown ownership without a prose test. `views.END_REASONS` (7) and `views.PROBLEM_CODES` (9) are validated by `views.problem_obj`, and `Meta.socket` emits `conflicting_programs` as that structured problem. `room.ROOM_ERROR_CODES` (10, validated in `Room._answer`), `room.HOLD_REFUSAL_CODES` (6 as `refusal_code`), `room.POLICY_ERROR_CODES` (6 as `policy_error_code`) and `address.RESOLVE_REASON_CODES` (22 as `reason_code`) close every refusal path. No live colon-splitting remains in `meta/items.py`, `meta/closes.py:_seed` or `seats/watch.py`: a watch item carries its 3-slot key and `watch.key_text(..., sort_keys=True)` canonicalizes slot 3's reason object without adding a slot, while `meta/__init__.py:_core` delegates AP cores to `anchor_ids.ap_core`.

### Primary root authority and concurrent sub-sessions

`seats_tenures` Migration #3 preserves all 26 columns and historical rows while
`seats_tenures_open_single` keeps one open Conductor, standing holder or root primary
(`sub_ordinal=''`). Primary sub-sessions coexist, including older parents and open
Workflowy pages without conversations; only these `workflowy_adopted` rows admit
NULL `session` and `backend`. `Seats.bind_sub_session` and `end_sub_session` reconcile
them directly, never through root handover. Holder, holds, caller identity, address
redirection and retirement notices remain root-only.
`Room.me` projects `has_primary_tenure` from all of the caller's standing rows, including
ended roots and open sub-sessions. `oc_room._caller_identity` consumes that projection:
an open root primary or inbox is Manager, a standing Desk is Desk, and a Manager birth
retains bootstrap authority only with zero primary tenure history. Sub-sessions and
retired Managers attest their own session, never Manager rank.

`align_primary_ordinals` aligns historical root numbers to Dock titles once, with
the `seats_meta.primary_ordinals_aligned_v1` latch (no `engine_schema` writes).
Duplicate titles prefer the open row, then the highest old number; losing history
retains its legacy title and a free number. Two-phase remapping also rewires primary
`successor_of` links. `Room.tenures` disables Meta's holder-first sort and uses strict
`(number DESC, sub_ordinal DESC)` ordering for its composite cursor.

`Room.active_session_references()` (`oc.sh room active-refs [--json]`) reads the
session union and per-source lists from open Conductor items, active Meta legs and
open tenures in one `Store.read_snapshot()`. Bare and bracketed AP sockets normalize
to `[ap:CORE]` before joining `meta_sessions`. Static pre-P7 SQL reads
`meta_legs(socket, execution_id, worker)` without runtime schema probing; a missing
or unreadable required table returns `unknown_coverage`, never a partial prune list.
W6-Host-Store owns adoption by History pruning; this query alone does not prune.

## What each signal proves

| Signal | Written by / stored at | Read by | Typed or text | What it proves |
|---|---|---|---|---|
| Native session ID and backend | Existing runtime launch owner | `row_binding`, backend adapters, `seat_turn` | Typed identity and ID grammar | Which runtime owns the execution, not that its output landed |
| Program, socket, parent and Conductor launch relationships | `vocab.opencode`, `claude`, `antigravity`; native metadata or host records | `RunningOwners`, `session_socket`, Meta feeds | Typed fields | Attribution and assigned destination; unstamped sockets remain unknown |
| Lifetime class and accounting owner | `session_kinds` registry resolved by `vocab` at every managed start | `vocab.class_of`, `metadata_of`, `SessionView.lifetime_class`, `Meta.claims`; usage readers consume birth attribution | Typed birth facts | Intended lifetime and accounting attribution; unstamped class reads `unknown` |
| Numbered Conductor binding | `tenures.bind` into `seats_tenures`; the root's `program_interface.sessions` is only the bounded one-way human mirror | `Room.tenures`, `conductor_now` | Typed row (`scope`, `role`, `number`, `sub_ordinal`, `version`) plus a raw mirror row | Which session holds a tenure; `state='open'` is the authority and `closed` is not native death |
| Archived Conductor rows | `tenures_backfill` (one-time, idempotent) into `seats_tenures`; frozen pre-cutover archive parts stay history | `Room.tenures` | Typed rows; frozen YAML/Dock parts | Historical identity; the backfill is parity-checked and never revives a retired holder |
| Canonical ConductorState | `engine.sqlite3` `prog_conductor_state` after cutover (W4-D); the root `program_interface.state` pointer and the rendered `⚙️ ConductorState` note are the `<= 8 KiB` one-way human mirror; pre-cutover, the root pointer else the exact direct-child title | `Bookkeeping.get_state` / `render_conductor_state`, `oc_registry.state_record` for legacy readers | Typed SQLite row plus a rendered YAML mirror | The current authored Conductor state; the mirror is never authority once `migrated_at` is set, and every writer fails closed (exit `75`) before it |
| `in_flight` socket, `session_id`, status | Conductor or bookkeeping state phases | `project_state`, start reconciliation; legacy steer placement | Structured authored YAML; steer uses regex and agent matching | Assignment and accepted start evidence, not present runtime activity |
| `DISPATCHED`, `RESULT`, `PARTIAL` in a title | Socket author and result author | Historical kind classifier and bookkeeping row classifier | Anchored text fallback | Legacy artifact classification; not Meta's landing test |
| `## Result`, `## PARTIAL`, `## Continuation` | Worker note write | `read_landing`, `leg_status`, `socket_marks`, socket doorbells | Literal headings outside fences | A current report marker; no content completeness, success or runtime ownership proof |
| A landing's `execution_id` / `message_uuid` header | The landing author; result boundary line from `oc_landing.result_boundary` | `rules.landing_attribution`, `_judge_landing`, `_reattribute` | Typed header lines after the heading, outside fences | Which episode a landing belongs to (`attributed: named`) |
| Socket wait's two unchanged reads | `oc_socket_wait.watch` observations | ID-less socket doorbell | Repeated note text equality | Observational quiet, not a transactional completion acknowledgement |
| `gate_record.artifact` and status | Artifact author | Bookkeeping `_Tree.record_row`; historical kind inference | Parsed record; anchored title fallback when absent | Artifact class / authored status, not a native turn-end receipt |
| `record_kind`, `refs` and `derived_from` | Historical NEXUS journal births only: `record_kind`/`refs` are removed create arguments (a stale one refused), and the internal `derived_from` kind-inheritance forwarding is gone | Program Core `birth_rows` when an older line carries them | Typed journal fields from before the standalone-NEXUS cut | Historical creation / identity metadata with its received provenance; a new birth carries node and AP identity only, so its authoritative kind is not known |
| Stored AP kind and provenance | Program Core `meta_records`, `meta_retypes` | `meta kind`, `meta kinds`, memory labels, `_read_children`, `_socket_legs` | Typed database row; may originate in text inference | A stored judgment, with `source` distinguishing birth, inference, backfill or retype; `socket` makes a root child a leg |
| Native phase, ownership and resumability | Runtime protocol / process evidence through existing adapters; OpenCode through `opencode.observe` | `seat_turn`; Meta feeds and session views | Typed projection of runtime evidence | Current execution state, distinct from socket landing |
| `meta_legs.status`, marker, human pointer, `noted`, `landed_at` | `Meta._read_socket` then `Meta.step` transaction | `Meta.socket`, `Meta.program`, Switchboard | Database projection of heading text | A committed observation when indexed |
| `meta_legs.execution_id`, `message_uuid`, `attributed`, `note_revision`; `meta_sessions.assignment` | `_judge_landing` and `_reattribute` in `Meta.step`; a session's newest assigning input | Leg status, `leg.changed`'s episode | Typed database fields | Whether the landing is the current episode's; an earlier episode's landing leaves the leg `running` |
| `meta_sessions.version` and the index identity | `Meta.step` (one store-wide sequence); a new identity after a drop | `index.session_changes` | Typed database fields | Which session rows changed since a cursor; a changed identity is a reset |
| `session.closed`, `session.forgotten`, `session.captured` | `Meta._plan`, `_forgotten_outside_history`, hourly `_history_facts` | `engine_events` readers | Typed event with `holds.decider` `{kind, ref}` | Who closed or forgot a session, as the card or History records it; `unknown` when neither does |
| Claims: tenure, base, watch | `holds.claims_of` over index rows, Seats' holders and owned watches | `Meta.claims` | Typed claim, `admitted: False` | That a session should stay; not a hold until its owner admits it |
| Feed cursor, source coverage and program version | `Meta.step` / `index`; keeper heartbeat | Meta readers | Typed database / coverage fields | What feeds were observed; not a per-session, all-stores completion receipt |
| Orthogonal assessment (13 facts) | `session_card.assess` over `card/1` plus explicit context | `Room.session.assessment`, `Room` callers | One pure dict in six groups, with closed structured `ReasonObj`s (`reason_obj`, `phase_reason_codes`) | Each fact separately; never a coarse boolean or a second FSM |
| Live-phase membership | `session_card.LIVE_PHASES` | `Room.sessions(running=True)`, `Room.program(running=True)` | Frozen set | Which phases are live; an unknown card is never live |
| Holder authority | `Room.holds`: `rules.acting_conductor` for a program, standing tenures for a role | `oc.sh room holds`, mutating callers adopting Room | Typed `{ok: True/False/None, holder, refusal_code}` with `HOLD_REFUSAL_CODES` on every refusal | Whether a session still holds the scope; `None` when unreadable |
| Pause, seal and card Result | Their existing owners; root, `prog_records` seal ledger, `prog_cards` (`CardsStore`) | Program Core status rules; `oc_pause.current`; `Room.card` | Typed SQLite records (`prog.records`, `prog.cards`) | Program-level intent / verdict; neither closes a native worker nor proves its report ingestion |

Sources: `scripts/oc_binding.py:row_binding`;
`scripts/engine/seats/tenures.py:bind,end,holder,history`; `scripts/engine/room.py:tenures`;
`scripts/engine/seats/mirror.py:reconcile_mirror`; `scripts/engine/seats/tenures_backfill.py:plan_backfill,apply_backfill`;
`scripts/oc_registry.py:state_record`;
`scripts/engine/meta/vocab.py:Start,lifetime_class,class_of,opencode,claude,antigravity`;
`scripts/engine/meta/rules.py:RunningOwners,session_socket,conductor_now,leg_status,socket_marks,landing_attribution,landing_counts`;
`scripts/engine/meta/holds.py:decider,claims_of`; `scripts/engine/meta/opencode.py:observe`;
`scripts/conductor_bookkeeping.py:state_adapter,project_state,_record_start_id,_Tree.record_row`;
`scripts/oc_steer.py:find_worker_socket`; `scripts/oc_landing.py:read_landing`;
`scripts/session_card.py:assess,effective_phase,lifecycle_state,collection_bound,reason_obj,phase_reason_codes`;
`scripts/engine/meta/views.py:END_REASONS,PROBLEM_CODES,problem_obj`;
`scripts/engine/room.py:ROOM_ERROR_CODES,HOLD_REFUSAL_CODES,POLICY_ERROR_CODES`;
`scripts/engine/seats/address.py:RESOLVE_REASON_CODES`; `scripts/engine/seats/watch.py:key_text`.

## Conductor bookkeeping, O(1) reads & bounded Conductor history Dock (W4-D)

W4-D moves a program Conductor's operational authority into `engine.sqlite3`. The `prog.bookkeeping` schema
(`SCHEMA_NAME = "prog.bookkeeping"`, `OWNERS["prog"] = "prog"`, `scripts/engine/prog/bookkeeping.py`) is the sole
authority for the baton and the operation ledger: `prog_conductor_state` (baton, `history_dock_ap`,
`last_rendered_sha256`, `handoff_active`), `prog_conductor_items` (in-flight, wait, scope entry, unreviewed
arrival), `prog_operation_journals` (the per-operation Phase-2 commit ledger, `A → B` safe), `prog_bookkeeping_meta`
(`migrated_at`, the exit-`75` gate every writer and `--baton` read fails closed on) and `prog_bookkeeping_reclaim`
(terminal journal directories queued for the detached reclaim child). Workflowy becomes a one-way human projection:
the `⚙️ ConductorState` note (`<= 8 KiB`, rendered monotonically from SQLite), the `#pinned` `📁 Conductor history`
Dock (`#wfy-ns--local` + connective) holding `Conductor log ·` / `Conductor Report · NNN` / `Conductor run ·`
nodes and the `<= 2 KiB` receipts, and the pointer-only `Handoff facts` (`<= 512 B`). `_light_context` reads the
root once at depth 1 and never a history-Dock child; the retired uncapped `BookkeepingRuntime.inventory` is
deleted, `BookkeepingRuntime.scope_inventory` reads only the named active scopes, and `Keeper` retention is strictly
SQLite-only (`< 5 ms`), with every journal-directory deletion left to a detached `oc.sh room bookkeeping reclaim`.

```mermaid
flowchart LR
    subgraph READ["O(1) Startup & Scoped Read (uncapped inventory DELETED)"]
        LC["_light_context (SQLite + root depth=1)<br/>0 history_dock_ap children read"]
        SI["BookkeepingRuntime.scope_inventory<br/>active scope only (excludes history_dock_ap & frozen siblings)"]
    end
    subgraph SAGA["OperationJournal Saga (conductor-bookkeeping/&lt;core&gt;/&lt;digest&gt;/)"]
        OJ["input.json + journal.json + execution.lock<br/>Phase 0 init → keyed effects → Phase 4 completed"]
    end
    subgraph SQL["engine.sqlite3 (scripts/engine/prog/ · SCHEMA prog.bookkeeping)"]
        META_G["prog_bookkeeping_meta<br/>migrated_at (exit 75 all 4 writers; flock + busy-Conductor +<br/>final live node.read SHA-256/version direct-MCP fence)"]
        PCS["prog_conductor_state<br/>#pinned history_dock_ap · last_rendered_sha256 · next_step · handoff_active (4 exits)<br/>(zero active_scopes_json/unhandled_returns_json/last_operation_key)"]
        PCI["prog_conductor_items<br/>in_flight · wait · scope_entry · unreviewed_arrival<br/>90d settled/retired prune (open never pruned)"]
        POJ["prog_operation_journals<br/>journal_key PK · phase2_committed_at + phase2_state_version (Cohort A backfilled, A→B safe)<br/>outcome (in_progress|completed|failed|unknown|abandoned)"]
        PBR["prog_bookkeeping_reclaim<br/>30d terminal journal_dir → detached oc.sh room bookkeeping reclaim"]
        TEN["seats_tenures.report_ap + version CAS (W4-A)<br/>sole (program, N)→Report link"]
    end
    subgraph WF["One-Way Workflowy Projection (O(1) Root)"]
        CS["⚙️ ConductorState (&lt;=8 KiB, monotonic current version)"]
        HD["📁 Conductor history Dock (#wfy-ns--local + #pinned + connective)<br/>Conductor log · / Conductor Report · NNN / Conductor run · (&lt;=2 KiB)"]
        HF["Pointer-Only Handoff Facts (&lt;=512 B)<br/>oc.sh room program [ap:P] --baton"]
    end
    ARCH["oc_archive_cut / oc-archive-daily<br/>candidate_ids descends #pinned Dock; ripeness checks pinned&amp;members only<br/>cuts ripe #frozen children (Dock held even on hand #frozen)"]
    PCS & PCI & TEN --> LC
    LC --> OJ
    SI --> OJ
    OJ -->|"Phase 0/2 (per-op ledger)/4"| PCS & PCI & POJ
    META_G -. "gates" .-> PCS
    POJ -->|"Keeper SQLite-only &lt;5ms"| PBR
    PCS -->|"Phase 3 keyed"| CS & HD & HF
    TEN -->|"Report continuation / CAS set_report"| HD
    HD --> ARCH
```

After cutover the ConductorState row above reads as: `prog_conductor_state` is the authority and the root's
`program_interface.state` pointer plus its rendered `⚙️ ConductorState` note are the one-way mirror. Before
cutover, the pointer and its exact direct-child title still answer for pre-cutover readers; every writer and every
`--baton` read fails closed with exit `75` until `oc.sh room bookkeeping migrate` commits `migrated_at`.

## The database and observation path

```mermaid
flowchart LR
    K["Keeper: nominal five-second pass"] --> A["Meta.step part A: OpenCode updated list, active set and bounded backfill"]
    A --> MIR["seats/mirror.reconcile_mirror (W4-A): adopt forward root rows, repair the ≤2-row human mirror"]
    A --> PA["_plan of A's sessions: inputs, turn ends through observe, CF-06 inbox reads; all through the OpenCode server"]
    PA --> TXA["meta tx A: OpenCode rows and events, meta_cursors.opencode.at, the session listing witness<br/>and the history's records, committed before any host call"]
    K --> B["Meta.step part B: Claude Catalog changes, Neon stored changes (never state), NEXUS activity journal"]
    TXA -.->|"A's sessions and events, in memory"| PB
    B --> PB["_plan of B's sessions: inputs and assignments, turn ends, session.closed with _close_fact's decider"]
    PB --> GONE["gone outside History: session.forgotten, decider unknown"]
    B --> READ["Change-driven root, registry, child and socket reads"]
    READ --> KINDS["_read_children: a child is a leg when its stored kind, else this pass's judgment, is socket"]
    READ --> JUDGE["_read_socket and _judge_landing: marker plus attributed episode, against the episodes A committed"]
    PB --> REATTR["_rebind and _reattribute: A's and B's sessions in the same pass"]
    PB --> TXB["meta tx B: Claude and Neon rows and events, legs with attributed landings,<br/>programs (A's touched ones bumped), tenures, kinds, every other cursor,<br/>the listing witnesses (listing.programs / listing.sessions),<br/>durable meta_program_truth and meta_leg_landings"]
    KINDS --> TXB
    JUDGE --> TXB
    REATTR --> TXB
    TXB --> RK["Durable meta_records (+10 typed cols) and meta_retypes,<br/>meta_program_truth and meta_leg_landings (outside meta.index.TABLES)"]
    TXA --> IDX["Rebuildable meta_sessions (+7 typed cols, has_card1) with version /<br/>meta_programs (+8 typed cols) / meta_legs (status reused) /<br/>meta_cursors (typed) / meta_index_meta"]
    TXB --> IDX
    TXA --> EVENTS["engine_events: observed transitions, session lifecycle facts, hold.* records"]
    TXB --> EVENTS
    IDX --> SUM["meta_program_summaries: one summary row per program, upserted by Meta.step<br/>semantic coverage_fingerprint (healthy heartbeats excluded) · dual next_transition_at"]
    SUM --> CHG["Room.programs: one keyset page + un-folded prog.*/tenure.* overlay;<br/>Room.changes(since, limit, kinds) over engine_events kind_id, head cursor on 0 matches"]
    K --> SEALS["records batch unreadable: Meta._seals → _SEALS_FAILED<br/>coverage.records='silent' · zero per-row port.seal (LG-106)"]
    IDX --> Q["Meta's read-only questions, Meta.claims included"]
    Q --> COLD["Fresh / unindexed path reads sources but writes no index rows"]
    K --> H["Meta.admit_holds: tenure and base registration claims against the holds on cards;<br/>releases with decider keeper; checks host hold advertisement"]
    H -->|"seat_turn.hold and release (seam 5)"| HOST["Claude host and Neon: holds on the card"]
    H --> EVENTS
    TXA --> IT["Watch intake: open card items and Program Core causes<br/>seats cursor follows the committed session versions"]
    TXB --> IT
    JUDGE -->|"two no-node passes on a live socket"| IT
    H -->|"hold_orphaned after two passes without a claim or ending record"| IT
    CEN["Daily census: standing item raise / clear --json"] --> WQ
    IT --> WQ["watch role: seats_items and seats_item_keys<br/>disposed keys stay indexed until their cause ends"]
    TXB -->|"after tx B: facts per row (class, derived program state, Conductor, holds, boundary)"| JD["watch.judge: the default judged again;<br/>part 2's final-close deadline"]
    JD --> WQ
    WQ -->|"items nudge (gates_coverage=false), 30 min undisposed"| WS["Existing watch holder"]
    WS -->|"close / stay / release, typed watch_seat item:N"| HOST
    WS -->|"dan disposition"| DAN["Classed watch-item card: inbox batch to Dan"]
    WS -->|"owner disposition"| OWN["Owner card: terminal act and deadline"]
    OWN -->|"a job's live Conductor: oc_steer's program relay, Standing seats writes"| CON["Program's Conductor"]
    OWN -->|"else the Manager on duty; a Manager's: the Desk, else Dan"| DAN
    WQ -->|"new for 24 h, default close or owner: keeper, undisposed:24h"| OWN
    WQ -->|"new for 24 h, default dan (close_stuck, release_stuck)"| DAN
    WQ -->|"new for 24 h, hold_orphaned: keeper, orphaned:24h"| HOST
    WQ -->|"OpenCode item at its deadline: OpenCode's own abort, keeper's final structured reason"| OC["OpenCode service"]
    WQ -->|"stay ends or dan / owner / steer / todo reaches 7 days<br/>cause still indexed"| WQ
    K --> HOUR["Stepped housekeeping: one step or piece per pass (P3 E3.2)"]
    HOUR --> PRUNE["index.prune_step: <=500 of <=2,000 indexed quiet sessions"]
    HOUR --> HIST["_history_facts: session.captured and session.forgotten, decider history"]
    HOUR --> RK
```

`Meta.step` commits in two `meta` transactions (P3 [ap:Y1I5DT] E1.2). Part A reads
OpenCode, which makes no call to the Claude host, plans its changed sessions (inputs,
turn ends, inbox reads, all through the OpenCode server) and commits their rows, their
events, `meta_cursors.opencode` and the history's two records before the Claude feed
is first read: a host that never answers delays no OpenCode card, and
`meta_cursors.opencode.at` moves every pass. Part B reads the Claude and Neon feeds
and the journal. Its planning starts from A's sessions and events in memory, so the
ownership ladder, `_rebind`, `_reattribute`, the turn-end card reads and a
Conductor's turn end see them in the same pass, and it bumps the programs A's
sessions touched. A session's row is written in one transaction, except an A session
that B's registry rebind moves, whose row B writes again. After the step, `Meta.admit_holds` checks host `hold` advertisement (`HostHolds.advertised`)
and asks the host for tenure and base holds (both Claude and Neon hosts now implement and
advertise `hold` and `release`; it stays inert only against an older resident host that does
not list `hold`, re-checking once a minute).

`meta_program_truth` and `meta_leg_landings` live in `meta.records`, outside `meta.index.TABLES`: `oc.sh meta
rebuild` drops only the rebuildable index, and the next pass projects the durable row back onto the `meta_programs`,
`meta_legs` and `Room.leg` answers.
`meta.records` Step 3 adds `episode_settled` only to `meta_leg_landings`, default 0. Cutover settles a running
marked historical leg only with complete session coverage, at least one matched session and every session closed
or ended; open and empty cohorts stay running. `room leg land --settle-historical` uses that same positive gate,
or `--confirm-frozen` with live frozen ancestry and idle, non-open episodes for every open session.
Historical `legacy_heading` landings may retain a SQL NULL input id; live `typed_api` still requires both ids.
`records.is_episode_settled` fences judgment, socket reads, reattribution and boundary promotion against clock-aware
later sessions/inputs. Explicit reopen, newer Continuation and new assignment reopen all clear the flag to 0.

W1-F3 adds the card-fact fingerprint, and W6-Engine-Typed moves the policy authority to SQLite. `Room.policy(P)`
reads `prog_records(kind='program_config')` alone — zero live Workflowy HTTP in every mode — and fails closed
(`not_indexed` before `prog_meta['engine_typed_migrated_at']`, `stage_config_missing` when the migrated store has
no config row); `oc_policy` and `oc_records_check --sync-mirrors` write only the one-way StageConfiguration pointer
or root `policy` island from that row, and `meta_programs`' pinned policy columns (`stage_config_handle`, `policy_source`,
`policy_json`, `policy_revision`, `policy_as_of`) are frozen by the post-cutover triggers. `Meta._plan` compares the full 12-field `_card_context_fingerprint` and emits ONE
coalesced `session.context` (`META_KINDS` + `oc_inbox_agent.RECORD_ONLY`) when any field changes, suppressing it
when `seat.ended` already fires in the same transaction while committing `facts['card1']` atomically;
`AGY_FACTS['context']` is deleted. `rules.conductor_now` carries the four typed `unknown_reason` values
(`backend_unreadable`, `session_not_indexed`, `card_missing`, `lifecycle_unknown`), and `Room._session_data`
promotes `generation`, `account`, `manager_session`, `display`, `prompt_drift` and `context` beside the W1-F2b
Conductor tenure fields. A primary-role tenure is the authority for `manager_session`: its title's
`Manager-Session-N` (else its `number`, with the tenure's `sub_ordinal`) wins over a card label, and the tenures
of an index-only or cold program read come from `seats_tenures` (`index.tenures_for`) rather than an empty list.

The watch intake follows each commit in a short `seats` transaction, using
`index.session_changes` and a cursor in the role's existing findings. Its cursor,
queue rows and key index commit together: a stop between the Meta commit and the
intake replays the rows on the next pass, without a second admission. OpenCode's
intake follows A before any host call; host cards follow B. Only items whose card
disposition is null are open. Queue dispositions never change a host's item:
`clear_item` records the cause ending and removes the key when a current producer
card proves it ended. Stale, pending or absent item evidence leaves the indexed
cause, original age and disposition unchanged; an unknown-work lifecycle can still
carry current item and hold evidence.
The intake also raises Program Core's `socket_unresolved`, OpenCode's bounded
`work_unknown` and `never_started`, and the hold step's `hold_orphaned`; every raised item carries its structured
`{'code', 'subtype', 'detail'}` reason and the 3-slot key, never a colon-packed string.
`collection_blocked` is a stuck reason, never a forced-close reason: its `work_unknown` subtype shares the
observation-only owner card and NULL deadline with direct `work_unknown`; an advisory closes only a finished job
without force, otherwise routes to the owner (a Manager's advisory goes to Dan). Other collection-blocked subtypes
go to the owner. Historical `stalled` labels remain readable but are no longer live forced intake.

`engine.seats.watch` owns the queue's dispositions and their terms. A `stay` ends at
its expiry or when current hold evidence proves its hold no longer stands; a
missing publication cannot release it early or extend its explicit expiry.
`dan`, `owner`, `steer` and `todo` last
seven days, except the reasons P3 §4.6 gives no term. A still-indexed cause then
reopens with a fresh nudge and 24-hour age, keeping its earlier disposition as
history. The existing watch role has one more `nudge` duty, not a new seat or duty
kind; that duty declares `gates_coverage = false` (Amendment B), so the watch's item
backlog never gates its coverage reading, while the inbox's `undisposed` nudge keeps
the default `gates_coverage = true`. Its holder alone disposes items through
`oc.sh standing item watch`; host refusals leave the item new.

Coverage is the check-in, never the queue. `engine.seats.health` evaluates it
fail-closed: a keeper heartbeat that never ran or is over five minutes old, a
`check-in` due time missing past its initial period, or the injected index liveness
reading ended or unread makes the watch stop covering on that first reading, with no
debounce and no Meta import or host call inside `seats/health.py`. That liveness is
`Meta.holder_live`, injected by `Keeper`, `oc.sh managers` (`oc_managers.read_standing`)
and `oc.sh standing health`; the keeper's coverage step never probes the host.
`clock.nudge` skips a watch item a rule already ended (`"default" in e` and its `how`
is `None`) while never skipping an inbox item, which carries no `default`. Guard 2 in
`test_engine_guards.py` allows `engine.meta` only in the exact seam
`SEATS_META_SEAMS = frozenset({"address.py"})`: every other `seats/*.py`, `health.py`
first, stays Meta-free, and the Switchboard stays banned everywhere in `seats/`.

The Switchboard's `owned_watch_counts` is the one count owner. It resolves an
indexed program's current Conductor through Meta; an unindexed or unreadable
program uses only its own indexed Conductor fallback, never a recursive cold
program read. Host row constructors remain pure; watched overlays use the
enclosing Meta's batch-scoped lazy owner reader, never a per-row live reader.
The accepted cold whole-program display exception still has no watched overlay.

A row's default is not fixed at intake (P3 rev 2.5, L4): after tx B, Meta hands
`watch.judge` its facts for each new row (the session's class; its program's state as
Program Core derives it, `ProgramView.status` through `items.program_state`, never the
raw `meta_programs.status` column, and none while unreadable; its version and Conductor;
its holds and last native boundary), and the owner judges the default again when they
change, at a reopen and at the 24-hour step. An `owner` card
goes to the session's nearest live owner: a job's live Conductor through oc_steer's
program relay, labelled `Standing seats writes:`; else the Manager on duty; a
Manager's to the Desk, else Dan. It names the terminal act (`oc.sh seat close ‹id›
--force`; for OpenCode `oc.sh seat cancel ‹ses_…›`) and part 2's final-close deadline.
Cards to the Manager, the Desk and Dan use the existing classifying
`oc_inbox_agent.alert` ingress and the `watch-item` batch row in `delivery.toml`
(Conductor ruling [ap:38FV1L]), never `Seats.deliver`, with no new Switchboard event.
The keeper's 24-hour step sends a `close` or `owner` default to that owner, a `dan`
default to Dan, and releases an orphaned hold itself; an OpenCode item's cause that
still stands at its deadline gets OpenCode's own abort from the keeper, never on a
Manager, a held session or one active within 48 hours, and never a close.

`Meta._records` re-reads tracked roots and already indexed leg nodes on journal
writes. `_read_children` reads the stored record kinds of the listing once
(`records.kinds_of`) and makes a direct child whose own AP is typed `socket` a leg;
an AP not typed yet takes this pass's judgment (`kinds.classify`, which the keeper
also stores; a cold read judges in memory and never stores). Only when no kind can be
read at all does the child's `#prog-result` tag decide, for that pass. It is not a
recursive inventory of every nested socket: a nested worker can be a program member
without a leg row. The views (`program`, `overview`, the fresh read, the shape) drop
an indexed leg whose stored kind says it is not a socket (`_socket_legs`). An unindexed
`Meta.socket` question can read its note directly without persisting that answer.
`Meta.program(fresh=True)` is also read-only.

Landing status is text-based, then attributed. Result becomes `done`, PARTIAL becomes
`partial`, and a later Continuation cancels either. With no marker, a started socket
is `running`, otherwise `dispatched`. `_judge_landing` then names the episode the
newest landing belongs to: its own `execution_id` / `message_uuid` header lines
(`attributed: named`; Neon's Result line counts), else the episode the leg row
recorded for the same marker, else the socket's current episode
(`attributed: observed`). A landing that is not the current episode's (another
session's, or the same session's for an input before its current assignment)
leaves the leg `running`. `_reattribute` applies the same rule without a note read
when a newer assignment reaches the socket; a question or a steer assigns nothing.
The row stores the marker's line and heading, the episode and the note revision.
`landed_at` is an observation clock. The index stores no Result body.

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
transaction. The kind tables survive `meta rebuild`. Every session row written
takes the next version of one store-wide sequence, and the index carries an
identity that is new after a drop, so `index.session_changes` is a feed a reader
can follow and must reset on a new identity. Index pruning runs in bounded steps (P3 E3.2), at most one step or hourly piece per
keeper pass: `index.prune_step` examines at most 2,000 entries of the expression index
on `COALESCE(recency, created, 0)` in `(age, rowid)` order and deletes at most 500 quiet
session rows older than thirty days whose program is absent or neither `running` nor
`halted`, judged inside the deleting transaction; the scan restarts from the oldest key
when it reaches its end and sleeps an hour after a zero-delete cycle. The SQL does not
additionally check native phase or archived state. Engine events (30 days), settled
once-only records, deliveries and recoveries (7 days) follow the same 500-of-2,000
stepped rule. Neither operation reaps native sessions. Durable kinds and retype history
have no automatic retention deletion here; Meta's hourly kinds-and-carriers writes commit
in 500-row `ap`-ordered steps over one hourly snapshot's compact carrier map. Per-program
diary and shape files are rebuildable exports, not decision inputs.

Sources: `scripts/engine/keeper.py:Keeper.run_pass,run,_housekeeping,_mirror_step`;
`scripts/engine/meta/__init__.py:Meta.step,_plan,_parked,_forgotten_outside_history,_history_facts,_records,_read_children,_read_socket,_judge_landing,_reattribute,_rebind,_rehydrate,_fresh_program,claims,admit_holds,housekeeping,_close_fact,_socket_legs`;
`scripts/engine/meta/feeds.py:read_journal,WorkflowyRecords,ServerOpenCode,HostHolds`;
`scripts/engine/meta/index.py:SCHEMA,session_changes,drop,prune`;
`scripts/engine/meta/records.py:kinds_of`; `scripts/oc_seat.py:wait_phase`;
`scripts/engine/store.py:Store.open,write`.

## The W4-E component after-diagram

`[ap:HO3JKL]` §6.6's component diagram after `W4-E`: `Meta.step` materializes the per-program summaries, `Room`
serves them read-only under the constant-SQL guard, and the Manager App follows `Room.changes` with zero
request-thread drains.

```mermaid
flowchart LR
    subgraph WRITERS["Single-Writer SQLite Producers (Zero Cross-Module Violations)"]
        MS["Meta.step (5 s, Store.write('meta'))<br/>dirty-set D + coverage_fingerprint change<br/>+ next_transition_at&lt;=now (pause.until, due_at, due_at+QUIET_GRACE)<br/>upserts changed meta_program_summaries · 0 churn on healthy heartbeats<br/>emits META_KINDS 'program.changed' on bundle change"]
        PR["W4-B ProgRecords (Store.write('prog'))<br/>emits PROG_KINDS (incl. seal_request_changed)"]
        ST["W4-A Seats Tenures (Store.write('seats'))<br/>emits SEATS_KINDS 'tenure.changed'"]
    end
    subgraph STORE["engine.sqlite3 (Indexed O(1) Query Surface)"]
        SUM[("meta_program_summaries<br/>PK handle · idx(is_running DESC, handle)<br/>coverage_fingerprint (semantic only)<br/>partial idx(next_transition_at)<br/>summary_json (0 json_extract)")]
        EV[("engine_events<br/>idx(kind, id) · RECORD_ONLY<br/>program.changed · prog.* (incl. pause_changed, config_changed) · tenure.changed · seat.*")]
        MS --> SUM & EV
        PR & ST --> EV
    end
    subgraph ROOM["Room Facade (Store.reader · O(1) SQL Trace Guard · listing_revision DELETED)"]
        RP["Room.programs(handles/keyset · 1 read_snapshot)<br/>check semantic coverage_fingerprint first (0 stale positive fields)<br/>1 SQL page &lt;2 ms + &lt;5 s read-only overlay for un-folded prog.*/tenure.*<br/>&amp; due boundaries (pause.until, due_at, due_at+QUIET_GRACE)"]
        RC["Room.changes(since, limit, kinds)<br/>head cursor on 0 matches · reset on prune"]
        RS["Room.program(sessions=True) batched<br/>Room._session_data['fork_at']<br/>Meta._seals _SEALS_FAILED (LG-106)"]
        RSESS["Room.sessions(since= · programs= · launched_by=)<br/>500-chunked k-way merge · include_history<br/>live ∪ History pruned (dedup, kind != 'warm')"]
        RREACH["Room.program_reach(handles)<br/>1 archive.sqlite3 open · exact live ∪ archive ids"]
        SUM --> RP
        EV --> RP & RC
    end
    subgraph APP["Manager App — Zero Request-Thread Drains · Zero meta.index · Zero PRAGMA data_version"]
        SB["SnapshotBuilder (background follower)<br/>Room.changes(PROGRAM_CARD_KINDS) → Room.programs(handles)<br/>0 drains on idle heartbeats · _EnginePauseCache DELETED"]
        OCP["OpenCodePrograms (background follower)<br/>Room.changes(SESSION_KINDS) · HTTP reads immutable snapshot"]
        VW["view_writer.managers → Room.sessions(kind='manager')<br/>server.py:3757 → Room.session['fork_at']"]
        RC --> SB & OCP
        RP --> SB
        RS & RSESS & RREACH --> VW
    end
```

## The W5-B.6 batched reads and holder parity

`meta.index` adds the partial index `meta_sessions_launched_by` (`min_writer_version=0`, `min_reader_version=0`) and one
`index.sessions(since=, programs=, launched_by=)` read: every 500-value cohort partition carries the same global
`(COALESCE(recency, created, 0), id)` keyset and limit before one exact descending k-way merge, and no stored `phase`
filter is added to a lifecycle projection. `Meta`'s `LibraryHistory` gains `pruned_for_programs(handles)` and
`program_members_summary(handles)` — one `archive.sqlite3` open each, `COALESCE(kind, '') != 'warm'`, the exact
`live_ids | archive_ids` union — which `Room.sessions(include_history=True)` and `Room.program_reach(handles)` merge,
and `SessionView` carries `agent`, `model`, `launched_by`, `archived` and `forgotten` without a per-row read.

`program_data` selects `open_tenure` once for all three answers: `Room.program`, `Room.holder` and
`Room.resolve("program:P")` return the same five statuses — `live` (the open tenure's holder and session), `not_live`
(open tenure metadata, no live session), `NO_ROW` and `SEALED` (clean `None` fields, never borrowed ended tenures),
and `UNKNOWN` (fail-closed, open-tenure metadata preserved). `PROGRAM_SUMMARIES_SCHEMA_VERSION = 3` marks that parity
change, so cached `NO_ROW` holders converge at Meta's one-time startup refresh in under 100 ms.

## The Workflowy snapshot reads: the hourly kinds-and-carriers cycle and the births pass

At source `d3f1e2d3`, each default-reading Meta instance owns one parsed-snapshot
cache shared by its birth and hourly paths. The companion only reads the daemon's
manifest-selected nodes-export file; it checks the current selection and file witness
on every default read, reusing unchanged nodes instead of parsing again, and decodes the
envelope only through `scripts/nexus_adapter.py` (strict manifest v1 + snapshot v1, never
a private fallback). This describes published source, not activation or the code loaded
by a resident keeper. A first or changed snapshot still requires a whole parse (about
275 MiB and 84,000 nodes at 12-08).

```mermaid
flowchart TD
  DAEMON["Workflowy MCP daemon: coalesced async nodes-export refresh"] --> SNAP["runtime nodes_export_cache/*_nodes_export_snapshot.json<br/>named by the newest cartographer_jobs/.coherence/*/manifest.json"]
  PASS["Keeper.run_pass (nominal 5 s)"] --> STEP["Meta.step part B: journal feed"]
  STEP -->|"births, default reader"| READ["records.read_snapshot(_cache=Meta._snapshot_cache)<br/>nexus_adapter.read_manifest_snapshot(cache=...): one entry per Meta;<br/>strict manifest v1 + snapshot v1 + epoch match; current path/device/inode/size/mtime/ctime witness"]
  SNAP -.->|"current selected path and file metadata"| READ
  READ -->|"unchanged witness: reuse cached nodes"| NODES["(path, nodes) returned to caller"]
  READ -->|"miss: release prior entry"| PARSE["nexus_adapter.parse_snapshot_v1: one JSON parse<br/>retain only if the post-read witness still matches"]
  PARSE --> NODES
  NODES -->|"births"| BROWS["records.birth_rows(journal items, nodes): program hints from ancestors"]
  PASS --> HK["Keeper._housekeeping: one retention step or hourly piece per pass, round-robin"]
  HK -->|"meta:kinds, ready about hourly"| KS["Meta.housekeeping_kinds_step"]
  KS -->|"cycle start, default reader"| READ
  NODES -->|"hourly cycle"| CMAP["records.carrier_map: compact ap -> carriers map kept in Meta._kinds_cycle"]
  NODES -->|"hourly cycle"| BF["records.backfill_kinds(snapshot=nodes, write_limit=500): first 500 rows"]
  KS -->|"later passes"| PUT["records.put_kinds_step: 500 planned rows a pass"]
  KS -->|"then"| REC["records.reconcile_carriers_step: 500 ap-ordered rows a pass"]
  REC -->|"exhausted"| DONE["cycle cleared; next_at = now + 3600 s"]
```

- **Default cache:** `nexus_adapter.snapshot_identity` checks the absolute selected path, device,
  inode, size and nanosecond mtime and ctime. A hit reuses the parsed nodes; a miss
  releases the prior entry before parsing. A changed or unreadable post-read witness
  leaves the successful observation usable but uncached. No content hash or source
  write is added; an unreadable current snapshot retains the callers' existing fallback
  and error behavior rather than serving old cached nodes. Every envelope is decoded by
  `nexus_adapter` alone (`read_manifest_snapshot`, `parse_snapshot_v1`, or
  `parse_archive_export` for a verified `{archive, nodes}` file); the retired
  `_read_export`/`_nodes_snapshot`/`_parse_nexus_snapshot_v1` decoders no longer exist.
- **Hourly cycle** (`meta:kinds`, P3 E3.2): the starting pass observes the snapshot
  through that cache and walks it for classification and the compact carrier map.
  Writes remain stepped at 500 rows a pass. The cycle retains its compact map and
  undrained rows, while the default cache retains the latest full parsed nodes;
  completing the cycle drops the map, not the cache.
- **Births pass** (`Meta.step`): any journal batch carrying births obtains nodes through
  the same cache for `birth_rows`' ancestor hints. It can run on any keeper pass,
  without another JSON parse while the selected file witness is unchanged.
- **Uncached readers:** an explicit `read_snapshot(path)` clears the cache entry and
  parses afresh, still through `nexus_adapter`. An injected `self.snapshot` callable
  bypasses the default cache and is invoked without arguments on each birth pass or
  hourly-cycle start. Other readers outside the keeper also go through the one adapter:
  `oc.sh meta backfill-kinds` and `oc.sh meta kindless` (through `read_snapshot`),
  `backup.engine.pack_nodes_group` (hourly backup group G, via
  `nexus_adapter.read_manifest_snapshot`), `oc_archive.measure_cache` (nightly size
  check and `oc_map_refresh`), and the archiving/sealed/carry-forward export readers via
  `nexus_adapter.read_archive_export`.

Sources: `scripts/engine/keeper.py:Keeper.run_pass,_build_housekeeping_slots,_housekeeping,_PieceSlot.run`;
`scripts/engine/meta/__init__.py:Meta.__init__,step,housekeeping_kinds_step`;
`scripts/engine/meta/records.py:read_snapshot,birth_rows,carrier_map,backfill_kinds,put_kinds_step,reconcile_carriers_step`;
`scripts/nexus_adapter.py:read_manifest_snapshot,snapshot_identity,parse_snapshot_v1,parse_archive_export`;
`scripts/backup/engine.py:pack_nodes_group`; `scripts/oc_archive.py:runtime_path,measure_cache`.

## Record kind birth is not Result landing

```mermaid
sequenceDiagram
    participant C as Creator
    participant N as NEXUS create / assign identity
    participant W as Workflowy
    participant J as Activity journal
    participant M as Program Core
    participant D as Engine SQLite
    C->>N: Create (no record_kind, no refs)
    Note over C,N: NEXUS refuses record_kind and refs; older journal lines may still carry the historical envelope
    N->>N: Apply the create
    N->>W: Create node with name and note
    W-->>N: Acknowledged node identity
    N->>J: Best-effort accepted births with node and AP identity only
    Note over N,J: Journal append is not an atomic fsynced transaction with Workflowy
    N-->>C: Creation acknowledgement
    M->>J: Read later whole journal lines
    M->>M: Known word, derivative source, or unknown
    M->>D: Commit AP kind with provenance
    Note over M,D: Birth replaces inference or backfill, never a birth or retype
    C->>W: Later append Result to the same socket note
    Note over W,D: The socket kind does not change, landing uses a separate note read
```

`config/record_kinds.toml` is the companion vocabulary: nineteen program record
words plus `page` and `unknown`; Docket entry words are separate. NEXUS accepts
neither `record_kind` nor birth `refs`: both are removed from its create surface,
and a stale top-level or nested argument is refused as removed / omitted rather
than ignored. Its internal kind-inheritance forwarding (`derived_from`) is gone
as well; it was never a public top-level create parameter. Companion creators
pass none of them, and kinds live in Workflowy tags, the export manifests and
Program Core's stored rows, so NEXUS stays standalone Workflowy tooling with no
companion vocabulary knowledge. An older activity line may still carry the
historical birth envelope `{node, ap, record_kind, refs, derived_from}`;
`birth_rows` reads it for historical classification, and an explicit historical
birth row keeps its received provenance. Operation `kind` remains the write
kind, and `assign_id` still emits a birth for an existing node. A new birth
carries node and AP identity only: `birth_rows` stores nothing for it, its
authoritative received kind is not known, and inference over tags, title and
gate facts supplies a typed judgment only. An inferred label is therefore never
authoritative received metadata.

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
Companion creators pass no birth arguments to NEXUS on `main`. Every create
call in production `scripts/` — `point.capture`, `dock.create`, `node.etch`,
`point.assign_id`, `point.extract` and `point.promote` — sends neither
`record_kind` nor `refs`, and `scripts/test_creator_record_kinds.py` enforces
that absence both at the real creators (quick and full program roots, cards,
steers and Q&A, Conductor artifacts, Relay reports and sockets, seals, door
mirrors, observer recovery pages, HTML reports, fork receipts and report
children, archive cuts, boom sockets and wait markers, run-on taps, inbox
digests, role handovers and ledger bundles) and by an AST scan of every
production script's create payloads. Kinds the companion still needs are
computed and stored on its side: inferred or retyped rows in `engine.meta.records`,
the export manifests' `record_kind`, and the vocabulary tags on the nodes.
A recipe's optional `next.record_kind` remains accepted as authored companion
data but is never forwarded (NEXUS would refuse it). Birth identity no longer affects a socket's kind
when a Result is appended, and never added a Result completion receipt.
<!-- record-kind-creator-census:end -->

NEXUS sources, relative to `workflowy-nexus-mcp-tools`:
`src/workflowy_mcp/freeze_state.py:record_birth,_frame_line,journal_append,read_activity` —
`record_birth` still collects the acknowledged node/AP identity birth, and
`journal_append`/`read_activity` serve `node.activity`; birth-metadata acceptance
and forwarding are removed. `src/workflowy_mcp/client/api_client_etch.py`
acknowledges the create; `server.py` serves capture, dock create, etch, extract,
assign ID and promote.
Companion sources:
`scripts/engine/meta/kinds.py:load_kinds,classify`;
`scripts/engine/meta/records.py:birth_rows,put,record,retype,backfill_kinds,reconcile_carriers,kinds_of`.

## Lifecycle facts, deciders and claims: what is built, what is not

Program Core records three coarse lifecycle facts in `engine_events`, each where it
observes its source, and never closes or deletes a native session itself:

- **`session.closed`**, in the step, when a Claude card's owner turns gone or a Neon
  card's absence is proved. `_close_fact` carries the card's owner facts as proof and
  a typed decider: the one on its `card/1`'s close when the host records one, else
  `collector` for Claude's `close_reason: collected`, else `unknown`.
- **`session.forgotten`**, in the step with decider `unknown` when a session is found
  gone (OpenCode 404, Claude tombstone) and History has no prune record for it; from
  the hourly History read with decider `history` when History pruned it.
- **`session.captured`**, from the hourly History read, when a program's capture moved.

`holds.decider` refuses any kind outside `DECIDER_KINDS` (`collector`, `watch_seat`,
`manager`, `dan`, `history`, `session`, `keeper`, `unknown`) and any ref that is not
one short scalar, so a decider is never prose; it carries `attested`, true only where
the host proved the caller. `Meta.claims` reads, for many sessions at once, the
claims Program Core can see: a standing tenure (Seats' holder of a role), a retained
base (lifetime class `base`, while the session is registered in the seat-base map)
and an armed watch (open Switchboard watches the session owns). Every reading Meta
makes comes from the session's `card/1` (P3 E2.1): `rules.reading` and
`rules.turn_ended`, `phase(card)` through one table, `failed` for an attention card
whose episode failed, and `waiting` for a done session that owns open watches (their
count from the Switchboard's one reader, `owned_watch_counts`, kept beside a host card as
`facts.watched`; an OpenCode card carries it itself).
Claude's flat Catalog card rows (H1 R4 + H2.1-wire) and Neon's stored cards ride on
their feeds' rows through part 2's adapters (`from_claude_row`, `from_neon_body`);
OpenCode's is written by Program Core's card writer (`opencode.observe`, which a
waiter's `oc_seat.wait_phase` shares) and stored as the row's `facts.card1`. Every runtime's start that names a socket stamps
`oc_landing.result_boundary` on the input it sends, its id chosen before the send:
fresh starts, dispatches and forks keep it with their first-input record, and a
follow-up stamps its own input; a Result carrying its line is attributed `named`.

Built and committed at `ef083cd7`:

- **Host holds and typed deciders:** Both the Claude host (`scripts/claude_headless/host.py`:
  `hold`, `release`, `close_input`) and Neon (`scripts/claude_headless/antigravity.py`:
  `hold`, `release`, `close`) implement and advertise `hold`/`release` and write typed
  `decider` objects onto closes and cards (`card_writer.py`).
- **Read-only Room and change-following callers:** `Room` (`scripts/engine/room.py`, 13
  read-only verbs over `Store.reader()`), `oc.sh room`, `ClaudeList.follow` (draining
  `Room.changes`), and `seat_turn.follow` (following `card/1` versions) are landed.
- **Host items:** Built on the host and projected through `engine/meta/items.py` into the
  watch queue.
- **`Room.health` close, release and durability slots:** answered, not reserved: `Room.health`
  reads `Meta.close_health` (per-generation `close_stuck` and `release_stuck`, the host
  durability status) beside the keeper heartbeat, role coverage and the watch backlog,
  strictly read-only.
- **`Room.policy` and `Room.active_conductor_blocker`:** landed. `Room.policy(P)` is the one
  policy reader (typed `prog_records(kind='program_config')`, zero live Workflowy HTTP, fail-closed `unknown`) and
  `Room.active_conductor_blocker` is the one active-Conductor launch guard, fail-closed
  `None` while coverage or holder authority is unknown and with retired tenures drained;
  `oc_launch`/`oc_preflight` ask both and run no private native busy or occupancy probe.
- **`proc_witness` adoption:** `proc_witness` is the shared stdlib `/proc/<pid>/stat` witness
  the W1-F2 consumers use; `host.witness` delegates to it too.

Not built at `ef083cd7`, and so not drawn above as behaviour:
- **Joint per-session completion receipt:** the existing source still does not join exact
  native completion, a complete socket Result revision, Program Core ingestion and
  conversation archive / row durability into one per-session receipt. A socket kind proves
  identity; a Result heading proves a marker observation; an attributed landing proves which
  episode the marker belongs to; a committed leg row proves that observation reached the
  index; a native phase proves runtime state. None substitutes for the others. Conversation
  trimming remains History's separate archive-first path.
