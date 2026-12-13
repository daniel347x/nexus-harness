# The Manager App's Programs pane and its link to the Claude host

**Beacon tag:** `opc-programs` (this page). `opc-pane` remains the whole Manager App's
umbrella label; `opc-room-api` covers the App's single read boundary (`app_room_hub.py`).
Related: `opc-host-callers` ([diagram](opc-host-callers.md): every
caller of the host and its cadence), `opc-view` ([diagram](opc-view.md): the View
page), `opc-marks` and `opc-rounds` (stars, read state, the rounds list), `opc-history`
(📦 History as the list's source).

**Scope:** how the Programs list (desktop `/sessions` and the phone's Programs frame,
`/m-programs.html`, which loads the same `static/sessions.js`) gets its rows, cards and
seal state today, from the browser through the App server (`transcription-pane/server.py`,
port 9911) to the Claude host, the OpenCode service, the engine's Program Core and local
stores. Cadences are source constants, not measured rates.

## Browser reads and their server routes

```mermaid
flowchart LR
    subgraph Browser["sessions.js (desktop and phone frame)"]
        Poll["poll(): 600 ms tick, each read on its own clock,<br/>paused while the page or frame is hidden;<br/>events pages only while card.turn is in progress or once on card move"]
        Hold["held /api/cards?ids=…&since=V&hold=25:<br/>one parked request per page (desktop conversation + composer)"]
        List["list(): Claude + Neon rows + reaping line<br/>every 3 s, one in flight, since-delta"]
        OC["ocList(): OpenCode rows, 15 s"]
        Cards["loadProgramCards: 10 s, held revision;<br/>full reads walk 100-core pages before adoption"]
        Progress["loadProgramProgress: 10 s, selected cores only"]
        Favorites["opcMarks item-favorites: its own 10 s cadence with rev;<br/>full reads walk 200-entry pages before adoption"]
        Act["pollOpenCodeActivity: 2 s (running strip)"]
        Seal["loadSealScan: only when scan_as_of moves"]
        Hist["useSource(true): 📦 History pages, on switch"]
    end
    subgraph Server["App server (one process, every tab)"]
        CR["Handler._claude_route<br/>→ ClaudeFacade.sessions → ClaudeList.answer<br/>(Room-backed snapshot + Conductor tenure/slots + 10-min change log +<br/>reaping + card flags + C6 observation);<br/>/api/claude/turns + ClaudeGlance keep local fast paths + Room.turns fallback"]
        CARDS["Handler._cards_route<br/>→ ClaudeList card map (<instance>.<rev>);<br/>foreign token at once, 503 on shutdown"]
        OR["Handler._opencode_route<br/>→ OpenCodePrograms.programs (Room membership/placement + running-program union +<br/>Conductor tenure + HTTP enrich + C6 observation, 8 s cache)<br/>/ .activity (1 s cache): native evidence + fresh Room projections + A7 unknown overlay"]
        PC["Handler._program_cards_route<br/>immutable snapshot by revision and page;<br/>unchanged envelope only when revision matches"]
         Builder["program-cards-builder: RAM projection only<br/>AppRoomHub programs, typed cards (prog.cards/prog.reports, Dan-only Needs you), stars, pauses and seals;<br/>rebuild changed cores, publish cards and seals together"]
        Truth["Room + session_card.assess<br/>phase, turn_live, settled and activity;<br/>process_kept is list availability only"]
        MF["Handler._marks_route → ItemFavoritesKind.read<br/>ItemStars.page: own index cache and revision,<br/>at most 200 entries and their retained notes"]
        PS["Handler._program_seal_route<br/>SealQueue over prog_records/prog_meta + SealScan state;<br/>HTTP 503 prog_migration_pending until cutover"]
        HR["Handler._history_route → HistoryArchive<br/>(local SQLite, no host)"]
    end
    Poll --> List --> CR
    Hold --> CARDS
    Poll --> OC --> OR
    Poll --> Cards --> PC
    Poll --> Progress --> PC
    Builder --> PC
    Truth --> CR
    Truth --> Builder
    Favorites --> MF
    Poll --> Act --> OR
    Seal --> PS
    Hist --> HR
```

A list GET never reads the host: it answers from `ClaudeList`'s immutable snapshot,
as a delta when its `since` token names the same instance inside the 10-minute log,
else as a paged full list (200 rows or 4 MiB per page, cursors held 120 s). The same
immutable snapshot publishes the follower's watched `card/1` map (`{session: card}` for
every session selected, opened or carrying an unresolved receipt within the last 600 s),
so server session-state answers make zero host `state` polls (P3 W2.1 + W2.2). Each
desktop and phone page holds one parked `GET /api/cards?ids=…&since=V&hold=25` request in
that same `<instance>.<rev>` revision space across Claude, Neon and OpenCode; a foreign
instance token (after an App restart) answers at once with every requested card, and
`PaneHTTPServer.shutdown()` closes `ClaudeList.condition` so every parked request answers
`503` immediately (P3 W2.3). First-page list replies and initial `/api/cards` answers also
carry P3 §4.8's `reaping` summary (combining cached `health.lifecycle` with read-only
`Meta.reaping` from the watch queue), painted in `#sessions-reaping` beside
`#sessions-host-load`, while `card/1` flags paint closed resumable sessions as
`closed · resumable`, apart from `gone` (P3 W2.5r). An exact-row
GET (`executionId=` or `uuid=`) watches its card and answers the newer of the snapshot's row
and the versioned lookup table's; a row the snapshot lacks is the lookup lane's (below).

Program cards use one immutable publication for every tab. A matching `rev` answers only
`{schemaVersion:1,revision:R,unchanged:true}`; otherwise `after` and `limit` walk at most
100 cores per page, including report, pause and seal metadata. The browser adopts the
whole single-revision walk; a changed revision starts it again at the current first page.
Only the builder joins local evidence, never a request thread. `SnapshotBuilder`
consumes AppRoomHub publications without opening SQLite; the Hub's event loop refreshes only
changed handles through `Room.programs(handles=…)`, and idle heartbeats cause no program drain.
Warm Hub publications share identity-matched immutable subtrees from the preceding
publication; new or changed containers are still detached before publication.
An unchanged inventory is not recursively copied on every lap. The preceding snapshot
is a construction-only input, not a retained snapshot chain. Committed name and mark
writes still wait for the same Hub cursor before a success response or Manager admission.
`pauses()` answers from the builder's own
snapshot, so `_EnginePauseCache`, `_engine_pause_cache` and `_seals_ledger_stamp` are gone,
along with every `PRAGMA data_version` read of `engine.sqlite3`. Room names and kinds fill only
missing display fields, joining typed `prog_cards`/`prog_owed`/`prog_reports` rows from `Room` (with Dan-only `Needs you` predicate) and the 5-field
`PAUSE_FIELDS` shape with zero direct `meta_*` SQL. `universe.session_key` normalizes canonical three-runtime session
keys across Claude, Neon and OpenCode. `/api/claude/glance` (`ClaudeGlance`) and
`/api/claude/turns` keep their local JSONL/ledger fast paths and fall back to read-only
the Hub's named turn reads on local miss; an unreadable engine is unavailable, not a null success.
Program cards implementation: `1d4dbaf5` (P3 W2.4; [ap:CNEDRD]).

Since W4-B, W5-B.1 and Tail Packet 3, both card local sections (`prog_records`) and authored
card/Owed/report sections (`prog_cards`, `prog_owed`, `prog_owed_owners`, `prog_reports`) live
authoritatively in `engine.sqlite3` behind `CardsStore`/`ReportsStore` and read-only `Room`
(`program-cards/CORE.json` is retired to one-time `oc.sh room cards migrate` input only). The
App's sole reader `AppRoomHub` follows `prog.*` (`prog.card_changed`, `prog.owed_changed`,
`prog.report_changed`, `prog.row_changed`), passes its already-open read-only `Store` to
`ProgramCards.all(store=...)` (via `Room.over(store)`, zero second reader and zero idle FDs),
and publishes immutable `cards_by_program` in RAM. `SnapshotBuilder` and `/progress` project
from the Hub's published RAM snapshot with zero request-thread readers; `/api/program-cards`
fails closed (`HTTP 503 prog_migration_pending`) until both `prog_meta['records_migrated_at']`
and `prog_cards_meta['migrated_at']` are stamped.

Item favourites keep `{schemaVersion,kind,revision,unchanged:true}` on a matching
revision. A first or changed read walks `after` and `nextAfter` pages of at most 200
keys, including retained notes. Each page uses `ItemStars`' own index cache and
revision; the marks client adopts the complete same-revision walk under its existing
read and write fences. A moved revision restarts at the current first page.
Item favourites implementation: `f098a19a` (P3 W2.4; [ap:CNEDRD]).

## The App's links to the host: the list follower, the card map and the lookup lane

```mermaid
flowchart TD
    Follower["ClaudeList: one 'claude-list-follower' thread per App server<br/>≤ 1 lap per second while a view or watched card was asked within 600 s;<br/>sleeps after 60 s without a request"]
    Lap["ClaudeList.follow (one lap)"]
    Health["health every 10 s (best-effort, 10 s backoff on outage)"]
    Changes["AppRoomHub RAM publication: sessions, programs, placements and coverage<br/>Hub owns journal pagination, identity resets and partial-discard failures"]
    Cards["_sync_cards: watched card map, 600 s<br/>seat_turn.card/changes(room_evidence=SNAP)<br/>stored engine card inputs and writer age come from RAM"]
    Fill["_fill: Hub session/program maps plus narrow host display enrichment<br/>Room Conductor tenure wins over native role;<br/>Hub unavailable is explicit, never host-only authority"]
    Members["_membership: universe() per view over canonical session_key evidence +<br/>Room.programs(running=True) / turn_live cores admitted to view=week;<br/>closes missing program/session edges via Room.program / Room.session<br/>(A7 unknown excluded from live view)"]
    Activity["program_activity every universe_idle_scan_minutes"]
     Project["_refresh_projections: every held row each lap,<br/>Room.session(index_only=True), no host fallback;<br/>canonical changes dirty rows even when host bytes stay identical"]
    Build["_build: projected records for live membership, order and successors;<br/>Room provenance protected from legacy placement overwrites;<br/>changed rows, immutable snapshot + seq log + cards/card_rev"]
    Lane["ClaudeList.lookup (P3 W2.6 + W2.1), on the asking request:<br/>positional Room.session(id) + optional native seat_turn.card enrichment<br/>(Room-only Neon workers readable; A7 unknown overlays card/1);<br/>integer card/1 versions; one read per id at a time, at most 4 in flight"]
    Table["lookup table (locked): read by exact-row and card answers;<br/>a row leaves once a published snapshot holds its id at its card/1 version or later"]
    Client["PaneHostClient.call: one method per fresh Unix socket,<br/>12 s budget, caller: app (R0, f8305a07)"]
    Host["Claude host (one core loop + Reader)"]
    Room["AppRoomHub only<br/>immutable RAM or a closed named read"]

    Follower --> Lap
    Lap --> Health & Changes & Cards & Fill & Members & Activity
    Changes & Fill & Members --> Room
    Health & Cards & Fill & Activity --> Client --> Host
    Cards --> Room
    Lap --> Project --> Build
    Project --> Room
    Lane --> Room
    Lane --> Client
    Lane --> Table
    Table -->|"_drain_lookups at each lap's start"| Build
```

Every browser tab, the desktop page and the phone frame share this one follower; the
browser's 3-second list read only reads its snapshot, and server session-state routes
(`/api/claude/state`, `/api/claude/target`, `target_info`, `manager_operation` identity,
`_agy_context` checks) read the snapshot's watched `card/1` map with zero host `state`
polls (P3 W2.1 + W2.2). `ClaudeHostObserver` consumes AppRoomHub publications; it opens
no Room or Store and owns no engine event cursor. `_room_place`,
`_room_to_record`, `_merge_room_host`, `_display_role` and `_lineage` project Room's
Conductor tenure (`tenure`, `conductor_n`, `is_conductor`) over stale native wire roles
while preserving Conductor self-fork and codebook-worker exclusions, `_membership` admits
`Room.programs(running=True)` and `turn_live` cores into `view=week` regardless of age and
closes program and parent edges from the Hub maps and named lookup. Hub witness changes
reset the observer instance and its log. An unreadable engine retains visible rows only
with an explicit unavailable observation,
`_envelope` emits additive C6 `observation: {status, asOf, coverage, reasons}` consumed by
`sessions.js` (unified `rowBackend`/`backendName` chips and labels, `backgroundCount -> null`
and `own: 'unknown'` on degraded observation, `opcSidebar.running()` `stale`/`unavailable`
propagation) and `running-strip.js` (keeping held rows under `dataset.source = 'stale'`
with diagnostic tooltips and never relabeling degraded reads `'live'`, identically on
desktop and `/m`), and `_sync_cards` overlays A7 `unknown` precedence over host `card/1`
enrichment even when host cards are absent or the host is unavailable. No engine-down
host follower remains. An exact-row
lookup (one execution, such as a just-launched Manager's row or a non-Manager Neon worker)
that the snapshot lacks is read by the asking request itself, the lookup lane (P3 W2.6 +
W2.1, `ClaudeList.lookup`): positional `Room.session` plus optional stored `seat_turn.card`
enrichment, never a wait on the follower's lap.
Both Claude and Neon lookup entries carry integer `card/1` versions, so the same version
rule applies to both: the locked table is drained at each lap's start only where the
follower's held card/row is older, and a table row retires only once a published snapshot
holds that id at its version or later. A lap can stretch from about a second to minutes
when the App is saturated; a lap of 30 s or more logs its wall and CPU time.
Room projection refreshes do not advance the host observation timestamp. Closed collected
Managers display as sleeping; other closed or ended Managers display as ended, with
same-workspace live successor metadata drawn from projected records.

### W1-F3 single-carrier projection and the program policy

The App's host links now carry one session-fact source. `ClaudeList._card_to_record` reads
`card/1`'s `context`, `display`, public `account` and `prompt_drift_of(card)` directly;
`_room_to_record` / `_merge_room_host` consume `Room._session_data`'s `generation`,
`account`, `manager_session`, `display`, `prompt_drift` and `context`, deleting the
hardcoded `'generation': 0` / `'account': {}` and never borrowing a previous generation.
`follow()` refreshes both `lastContext` and `contextReadout` on a coalesced
`session.context` event (and same-tx `seat.ended`) with zero `_fill()` refill and zero
host-summary polling; Neon compaction flips immediately to `state='unknown'`, and pruned
rows stay honestly unknown. `_BASE_SESSION_FIELDS` no longer carries `context_windows`,
`_BASE_GENERATION_FIELDS` no longer carries `last_completed_model_call`/`context`, and
`_learn_windows`, `_host_context_windows` and `context_readout_for_uuid` are deleted.
Program policy reads follow `Room.policy(P)`: a `--full` launch writes `seed_stub: true`
in its root policy and seeds `meta_programs` immediately, so the first 5 s step is not a
gap; `oc_policy.{adopt_stage_configuration,cleanup_superseded_root_stub}` are the only
Workflowy-writing policy orchestrators, and they persist through
`Meta.upsert_program_policy` without naming `meta_*` tables.

```mermaid
flowchart LR
    subgraph HOSTS["Runtime Host Core (Warm Restart Restages)"]
        CL_STORE["host.sqlite3:sessions<br/>last_completed_model_call + context_windows<br/>CARD_FORMAT 4→5 background restage"]
        NE_STORE["host.sqlite3:agy_records + agy_cards<br/>agy_context.context_report (fat host-internal)<br/>Runtime._warm_backfill_slice card1.context restage"]
        DIAG["Host RPC ONLY: agy_reads.answer<br/>mcp_context_context_status · oc_agy --diagnostics · oc_ask"]
        NE_STORE -->|"fat sibling (host-internal)"| DIAG
    end
    subgraph CARD["Pure Single Carrier (session_card.py)"]
        ADP_C["card_writer._claude_context"]
        ADP_N["card_writer._neon_context"]
        SC["session_card.card(..., context=None)<br/>_context() &lt;=512 B · prompt_drift_of()"]
        CL_STORE --> ADP_C --> SC
        NE_STORE --> ADP_N --> SC
    end
    subgraph ENGINE["Engine Room (store.py + meta + room)"]
        META["Meta._plan (1 SQLite BEGIN IMMEDIATE tx)<br/>facts['card1'] (AGY_FACTS['context'] DELETED)<br/>full _card_context_fingerprint → META_KINDS 'session.context'<br/>(suppressed if seat.ended already fired for sid)"]
        EV["engine_events<br/>'session.context' in oc_inbox_agent.RECORD_ONLY"]
        RM["Room._session_data<br/>generation · account · display · prompt_drift · context"]
        SC --> META --> EV
        META --> RM
    end
    subgraph READERS["Zero-Fallback Consumers"]
        APP["ClaudeList.follow(:1815–1925)<br/>reloads any cc-/agy- event → _merge_room_host<br/>lastContext & contextReadout (unknown if None;<br/>context_readout_for_uuid DELETED)"]
        SB["switchboard/checks.py:context_of<br/>reads card/1.context (Claude RPC DELETED)"]
        CLI["oc_claude · oc_agy · oc_managers · oc_engage<br/>Room._session_data (neutral prompt_drift copy)"]
        EV --> APP
        RM --> APP & SB & CLI
    end
```

## OpenCode rows, cards and seals

```mermaid
flowchart LR
    Read["OpenCodeNativeObserver: Hub session/program maps in RAM<br/>optional native HTTP display enrichment and activity;<br/>one coherent publication with C6 observation and unknown precedence"]
    Row["opencode_row + project_turn_truth + opencode_evidence:<br/>Room program/parent precedence (including agy- parents) + top-level Conductor kind/conductorN (forks excluded);<br/>canonical phase and turn_live, unknown lifecycle suppression"]
    Universe["universe(): one membership rule over canonical session_key:<br/>live or waiting · ★ or 📌 · unsealed activity<br/>inside idle_unsealed_days · the view's age window"]
    Scan["SealScan: every 30 min a niced child<br/>oc.sh seal --unsealed --json<br/>--root-cache PATH, last --changed-since MARK"]
    Roots["Child-owned seal-roots.json<br/>{program: {version, root, read_at}}<br/>write beside, then rename"]
    WF["Workflowy root reads: moved versions, missing entries,<br/>or programs not indexed by Program Core;<br/>full at start, daily, or unreadable Program Core / root file"]
    Judge["Every program rejudged each scan:<br/>fresh cards, seal ledger, session stars and clock"]
    OCS["OpenCode service :4096 (enrichment &amp; activity fast path)"]
    Room["AppRoomHub snapshot<br/>unknown stays unknown; resident done is not working"]
    Meta["engine Program Core (Meta)"]

    Room --> Read
    OCS -.->|"enrichment; httpDegraded on outage"| Read
    Read --> Row --> Universe
    Scan --> Roots
    Meta -->|"read-only program versions"| Scan
    Scan --> WF
    Roots --> Judge
    WF --> Judge
    Judge --> Seal2["seal queue / ⏳ 🔓 filters"]
```

`OpenCodeNativeObserver` treats the Hub's canonical Room facts as the authority for
membership, placement, Conductor tenure and lifecycle. It preserves pre-window running
programs in `view=week` and passes Room
`is_conductor` and `conductor_n` through `places` so `opencode_row` emits top-level
`kind='conductor'` and `conductorN` (forks excluded), enriches optionally from OpenCode HTTP
(retaining Room rows with `httpDegraded: true` when HTTP is down and emitting additive C6
`observation`), and `_publish_snapshot` commits rows, unknown IDs, the session-revision-keyed
running cores and universe evidence under one lock. An unavailable Hub is always
`status = 'unavailable'`, even when prior rows remain visible, so
`unknown` suppresses native busy/shell waits and `/api/opencode/activity`.
W2.7's delta from base `6a9e1839` is recorded in [ap:7CJ1T2], including the landed commit and fixture evidence.
The pane keeps only MARK and the final status rows; the seal child owns the root-read file under
`$XDG_STATE_HOME/opencode-companion/pane/` (`~/.local/state` when unset).

Since W4-B the seal queue itself is in the engine's store: `SealQueue` entries are
`prog_records(kind='seal_request')`, and `paused`/`deadlines`/`docks` are
`prog_meta('seal_queue_meta')`, read and written through `ProgRecords` and projected read-only by
`Room.seal_queue`; the retired `seal-queue.json`, its `.lock`, `program-seals.jsonl` and the
SealQueue `fcntl.flock` are gone. `Handler._program_seal_route` answers HTTP `503`
`prog_migration_pending` with `Retry-After: 5` on both GET and POST until cutover, instead of an
empty queue or an "unsealed" answer, and `SealQueue.recover()` reschedules an interrupted running
entry after a restart. `SealScan`'s inputs are unchanged: `oc_seal_ledger` reads the seal ledger
from `prog_records(kind='seal')` behind its preserved public API.

## The single-reader component topology

`Meta.step` materializes per-program summaries; `Room` serves them read-only under the
constant-SQL guard, and only `AppRoomHub` reads them for the App. `Room.programs` reads the optional handle-scoped seals on its own Store
inside that same WAL snapshot, through `Meta._seals` → `WorkflowyRecords.seals` →
`oc_seal_ledger.latest` → `ProgRecords.seals_latest`. Coverage reads only the registered feed
cursors, session cohorts read only their programs' Conductor tenures, and a read-only
`Room.session` shares one table census across schema probes. `oc_meta.open_meta` propagates
an unavailable engine store instead of substituting an in-memory store.
Read-only Meta instances also bind `WorkflowyRecords` to their supplied Store:
single-program shapes, card reads and Boom joins cannot open a nested seal/card reader.

```mermaid
flowchart LR
    subgraph ENG["engine.sqlite3 (WAL · single mutators per module)"]
        EV["engine_events<br/>SESSION + PROG + TENURE + MARK_EVENT_KINDS<br/>subject = domain_kind:entity_id · RECORD_ONLY"]
        MT["meta_* · seats_tenures · prog_* · mark_*<br/>scoped feed cursors and Conductor tenures;<br/>Room.programs single-snapshot seals"]
    end
    subgraph HUB["Manager App · sole engine reader (app_room_hub.py)"]
        ARH["AppRoomHub: 1 daemon · 1 non-reentrant _io_lock<br/>HubReentrancyError on same-thread reentry<br/>1 shared Store.reader → Room + MarkStore · table_census<br/>full paged cold reads; exception OR failed envelope → unavailable<br/>per-ID sessions/programs · per-entity mark patches · 0 idle FDs<br/>demand-driven 5 s health · closed named reads"]
        SNAP["Frozen CoW HubSnapshot · MappingProxyType<br/>sessions · programs · cards · marks · seals_latest · seal_queue<br/>pauses · primary_holder · placements · names · migration flags"]
        ARH --> SNAP
    end
    subgraph OBS["Non-SQLite observers"]
        CHO["ClaudeHostObserver: host IPC and 10 s health<br/>seat_turn(room_evidence=SNAP) · launch rows<br/>owns 10-minute Claude since-delta log"]
        ONO["OpenCodeNativeObserver: native HTTP over RAM state<br/>unavailable engine never becomes native-only authority"]
    end
    subgraph HTTP["Manager App routes"]
        R1["/api/claude/sessions · /api/cards · /api/opencode/*"]
        R2["marks · pins · cards/progress · launch defaults · SealQueue"]
        R3["Named reads: bodies · versions · retained stars · lookup/glance<br/>shape · turn facts ≤ 2000 · View context ≤ 500 · Boom metadata<br/>body verification after releasing the Hub lock"]
    end
    SEP["Separate stores · SerializedConnection retained<br/>usage.sqlite · history/archive.sqlite3 · opencode-managers.sqlite3"]
    EV -->|"Room.changes, 7 columns"| ARH
    MT --> ARH
    SNAP --> CHO & ONO & R2
    CHO & ONO --> R1
    ARH -->|"unavailable → HTTP 503"| R3
    POST["App edits: Store.open mutator → committed event ID"] -->|"refresh_domain_sync, 2 s<br/>timeout → HTTP 503 committed:true, snapshot_fresh:false"| ARH
```

A tag event addresses one subject's tag cohort, not one assignment row: the Hub uses
one indexed `list_marks("tag", subject=...)` read and replaces only that cohort.
Other mark domains use one entity lookup. The four engine-reading follower loops,
request-triggered private readers, temporary TTL caches, generic SQLite proxy and
engine-down memory/native-HTTP substitutes are retired. `SerializedConnection` remains
only for the three separate stores above. App mutations keep `Store.open()` and wait
for their own committed cursor; a failed wait is a no-store HTTP 503 with the receipt,
not a misleading stale 200.

### One Room for a program page: exact sessions and History reach (W5-B.6)

A program page and the NOW view no longer walk sessions one at a time. The batched read uses one read-only `Room`,
exact indexed windows and one History open: `Room.sessions(programs=[…], include_history=True)` chunks programs at 500
under one global `(COALESCE(recency, created, 0), id)` cursor and merges live rows with History-pruned rows through
`LibraryHistory.pruned_for_programs` (deduplicated by id, `COALESCE(kind, '') != 'warm'`); `Room.program_reach([…])`
answers each program's all-age reach with one `archive.sqlite3` open. The holder projection is one five-status
selection shared by `Room.program`, `Room.holder` and `Room.resolve` — `NO_ROW` and `SEALED` answer clean `None`
fields, `NOT_LIVE` and `UNKNOWN` keep the open tenure's metadata, and a live holder carries its session — and
`PROGRAM_SUMMARIES_SCHEMA_VERSION = 3` refreshes cached `NO_ROW` holders at Meta's one-time startup pass in under
100 ms.

```mermaid
flowchart LR
    REQ["program page · oc.sh view · pane_programs"] --> P["Room.programs(handles=[…])"]
    REQ --> S["Room.sessions(programs=[…], include_history=True)"]
    REQ --> R["Room.program_reach([…], include_history=True)"]
    S -->|"500-handle chunks · one global<br/>(COALESCE(recency,created,0), id) cursor"| ENG[("engine.sqlite3<br/>meta_sessions_age · meta_sessions_program<br/>partial meta_sessions_launched_by")]
    S -->|"live ∪ pruned, dedup by id<br/>COALESCE(kind,'') != 'warm'"| HIS[("history/archive.sqlite3<br/>one read-only open per call")]
    R --> HIS
    P --> TEN["open_tenure (5 statuses)<br/>live · not_live · NO_ROW · SEALED · UNKNOWN"]
```

## Where cost grows with programs and sessions

- `ClaudeHostObserver._membership` re-runs `universe()` over its RAM evidence and closes
  missing programs and ids through Hub maps and named lookup,
  on any lap where a row changed.
- `/api/program-cards`: O(1) for an unchanged revision, otherwise at most 100 cores and
  their metadata per request. The one builder indexes evidence by core and reprojects
  only changed cores; its cost is shared by every page.
- `/api/opencode/programs`: projects Hub inventory and enriches from OpenCode
  HTTP pages of 500 for display evidence, retaining live sessions outside
  the selected age window. Native activity never overrides canonical work truth.
- `/api/opencode/activity` overlays the newest Hub generation on its independent native
  activity cache in RAM. Canonical idle parents may show
  best-effort waiting over active descendants; unknown projections never borrow native busy.
- Only the Hub reads `Room.changes`; inventory baseline rows have record-only
  `session.changed` invalidations, so a newly indexed, message-free Manager is not missed.
  Canonical coverage transitions reproject only the affected cached backend cohort.
  A primary-holder lookup in the same lap also covers event-free standing-role bindings.
  The raw HTTP activity cache retains its independent clocks and failure disclosures;
  Room-unknown native activity is excluded after its condition is released.
- `SealScan`: every 30 minutes, one local version read and all local status inputs; Workflowy root reads only for
  moved versions, missing entries or unindexed programs. A full scan reads every unsealed root at start, daily,
  or when Program Core or the root file cannot be read.
- Each list page is a deep copy of up to 200 rows or 4 MiB.

The rounds list has no route of its own: `conversation-rounds.js` paints it from the
conversation pages (`/api/claude/events`, lean) and the read marks
(`/api/marks/round-reads`). ★ on items (`/api/item-stars`, `ItemStars`) and ★ on
programs (`SessionPins`, joined into cards and `universe()`) are different stores.
