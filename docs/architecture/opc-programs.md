# The Manager App's Programs pane and its link to the Claude host

**Beacon tag:** `opc-programs` (this page). `opc-pane` remains the whole Manager App's
umbrella label; `opc-room-api` covers the App's read-only Room readers (`pane_room.py`).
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
        Builder["one program-cards-builder thread (singleflight follower)<br/>Room.changes(PROGRAM_CARD_EVENT_KINDS) → Room.programs(handles=…);<br/>local card store, ★ SessionPins, canonical turn_live, quiet_since, pause and lifecycle;<br/>rebuild changed cores, publish cards and seals together"]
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
is a singleflight background follower on canonical `Room.changes(kinds=PROGRAM_CARD_EVENT_KINDS)`;
each event refreshes only the changed handles through `Room.programs(handles=…)`, and idle
heartbeats cause no `Room.programs` call at all. `pauses()` answers from the builder's own
snapshot, so `_EnginePauseCache`, `_engine_pause_cache` and `_seals_ledger_stamp` are gone,
along with every `PRAGMA data_version` read of `engine.sqlite3`. Room names and kinds fill only
missing display fields, preserving local `ProgramCards` authored sections and the 5-field
`PAUSE_FIELDS` shape with zero direct `meta_*` SQL. `universe.session_key` normalizes canonical three-runtime session
keys across Claude, Neon and OpenCode. `/api/claude/glance` (`ClaudeGlance`) and
`/api/claude/turns` keep their local JSONL/ledger fast paths and fall back to read-only
`Room.turns` via `pane_room.py` on local miss.
Program cards implementation: `1d4dbaf5` (P3 W2.4; [ap:CNEDRD]).

Since W4-B the card's local sections (`stop`, `waits`, `milestones`, `resumed_at`/`resumed_how`) live in `engine.sqlite3` `prog_records` behind `ProgramCards`/`ProgRecords`, and `program-cards/CORE.json` is a rebuildable Workflowy card cache only. The builder's `_cards_mark`, `_seals_ledger_stamp` and `_queue_mark` are O(1) SQLite witnesses (`ProgRecords.change_witness` over `PRAGMA data_version`), so a SQLite-only `resume`/`stop`/`typed_wait`/`milestone`, a seal-ledger append or a SealQueue submission invalidates `_cards_cache`/`_seal_cache` immediately without touching `CORE.json`; each witness propagates `ProgNotMigrated` rather than answering an empty mark, and `/api/program-cards` (including `/progress` and `?core=`) answers HTTP `503` `prog_migration_pending` with `Retry-After: 5` until the one-time `oc.sh room prog migrate --apply` sets `prog_meta['records_migrated_at']`. `change_witness` is interim for W4-B and retires onto `Room.changes(kinds=…)` in W4-E.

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
    Changes["Warm Room delta: Room.changes(since, limit=100, kinds=SESSION_EVENT_KINDS)<br/>via pane_room.py, paged; reset refills on retention gap / backward head /<br/>store replacement; initial no-store start keeps legacy host changes"]
    Cards["_sync_cards (P3 W2.1 + A7): watched card/1 map ({session: card}, 600 s);<br/>seat_turn.changes(cursor, ids=…, hold_s=0) per store (+ read-only engine index<br/>for OpenCode), then _overlay_unknown_cards enforces Room-unknown precedence"]
    Fill["_fill: complete Room.sessions drains for Claude and all Neon roles (fixes F28),<br/>reused without a read while Room.listing_revision's session counter is unchanged;<br/>plus pane_room.drain_programs(running=True), validated before publication,<br/>enriched locally via host selectors (Room Conductor tenure wins over wire role);<br/>fail-closed retention + C6 observation on store or drain errors"]
    Members["_membership: universe() per view over canonical session_key evidence +<br/>Room.programs(running=True) / turn_live cores admitted to view=week;<br/>closes missing program/session edges via Room.program / Room.session<br/>(A7 unknown excluded from live view)"]
    Activity["program_activity every universe_idle_scan_minutes"]
     Project["_refresh_projections: every held row each lap,<br/>Room.session(index_only=True), no host fallback;<br/>canonical changes dirty rows even when host bytes stay identical"]
    Build["_build: projected records for live membership, order and successors;<br/>Room provenance protected from legacy placement overwrites;<br/>changed rows, immutable snapshot + seq log + cards/card_rev"]
    Lane["ClaudeList.lookup (P3 W2.6 + W2.1), on the asking request:<br/>positional Room.session(id) + optional native seat_turn.card enrichment<br/>(Room-only Neon workers readable; A7 unknown overlays card/1);<br/>integer card/1 versions; one read per id at a time, at most 4 in flight"]
    Table["lookup table (locked): read by exact-row and card answers;<br/>a row leaves once a published snapshot holds its id at its card/1 version or later"]
    Client["PaneHostClient.call: one method per fresh Unix socket,<br/>12 s budget, caller: app (R0, f8305a07)"]
    Host["Claude host (one core loop + Reader)"]
    Room["read-only Room via pane_room.py<br/>(Store.reader on engine.sqlite3; zero meta_* SQL)"]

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
polls (P3 W2.1 + W2.2). When the engine store is present, `ClaudeList` reads read-only
`Room` and `Room.changes` through `pane_room.py`: `_fill` drains all Claude and Neon roles
plus `pane_room.drain_programs(running=True)` (refreshed once a minute in `follow` with
separate lap-level `_room_error` and `_programs_error` tracking), `_room_place`,
`_room_to_record`, `_merge_room_host`, `_display_role` and `_lineage` project Room's
Conductor tenure (`tenure`, `conductor_n`, `is_conductor`) over stale native wire roles
while preserving Conductor self-fork and codebook-worker exclusions, `_membership` admits
`Room.programs(running=True)` and `turn_live` cores into `view=week` regardless of age and
closes program and parent edges via `Room.program` and `Room.session`, `follow` tracks
paged `Room.changes` deltas with clean reset refills on retention gaps, backward heads or
store replacement (retaining the prior list fail-closed if an established store disappears),
`_envelope` emits additive C6 `observation: {status, asOf, coverage, reasons}` consumed by
`sessions.js` (unified `rowBackend`/`backendName` chips and labels, `backgroundCount -> null`
and `own: 'unknown'` on degraded observation, `opcSidebar.running()` `stale`/`unavailable`
propagation) and `running-strip.js` (keeping held rows under `dataset.source = 'stale'`
with diagnostic tooltips and never relabeling degraded reads `'live'`, identically on
desktop and `/m`), and `_sync_cards` overlays A7 `unknown` precedence over host `card/1`
enrichment even when host cards are absent or the host is unavailable (initial no-store
startups keep the legacy host follower). An exact-row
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
    Read["OpenCodePrograms._read_snapshot / _publish_snapshot (background)<br/>Room.sessions + drain_programs(running=True) + Room.program via pane_room.py,<br/>session inventory reused without a read while Room.listing_revision's session counter is unchanged;<br/>session_card.LIVE_PHASES / turn_live, optional OpenCode HTTP enrichment,<br/>single-lock publication with C6 observation and A7 unknown precedence"]
    Row["opencode_row + project_turn_truth + opencode_evidence:<br/>Room program/parent precedence (including agy- parents) + top-level Conductor kind/conductorN (forks excluded);<br/>canonical phase and turn_live, unknown lifecycle suppression"]
    Universe["universe(): one membership rule over canonical session_key:<br/>live or waiting · ★ or 📌 · unsealed activity<br/>inside idle_unsealed_days · the view's age window"]
    Scan["SealScan: every 30 min a niced child<br/>oc.sh seal --unsealed --json<br/>--root-cache PATH, last --changed-since MARK"]
    Roots["Child-owned seal-roots.json<br/>{program: {version, root, read_at}}<br/>write beside, then rename"]
    WF["Workflowy root reads: moved versions, missing entries,<br/>or programs not indexed by Program Core;<br/>full at start, daily, or unreadable Program Core / root file"]
    Judge["Every program rejudged each scan:<br/>fresh cards, seal ledger, session stars and clock"]
    OCS["OpenCode service :4096 (enrichment &amp; activity fast path)"]
    Room["read-only Room (pane_room.py)<br/>unknown stays unknown; resident done is not working"]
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

`OpenCodePrograms` treats read-only `Room` (`pane_room.py`) as the authority for OpenCode
session membership, placement, Conductor tenure and lifecycle: `_read_snapshot` drains
`Room.sessions` and `pane_room.drain_programs(running=True)` (retaining pre-window running
programs in snapshots and `view=week` via `turn_live` and `session_card.LIVE_PHASES`), and
`Room.program`, or reuses the last validated session drain while `Room.listing_revision`'s
session counter is unchanged, so an idle refresh reads no session rows; it passes Room
`is_conductor` and `conductor_n` through `places` so `opencode_row` emits top-level
`kind='conductor'` and `conductorN` (forks excluded), enriches optionally from OpenCode HTTP
(retaining Room rows with `httpDegraded: true` when HTTP is down and emitting additive C6
`observation`), and `_publish_snapshot` commits rows, unknown IDs, the session-revision-keyed
drain, running cores and universe evidence under one lock (marking retained caches
`observation.status = 'stale'` and no-cache errors `'unknown'` on `roomDegraded`) so A7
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

## The W4-E component after-diagram

`[ap:HO3JKL]` §6.6's component diagram after `W4-E`: `Meta.step` materializes the per-program summaries, `Room`
serves them read-only under the constant-SQL guard, and the three App followers read `Room.changes(kinds=…)` with
zero request-thread drains. `Room.programs` reads the optional handle-scoped seals on its own Store
inside that same WAL snapshot, through `Meta._seals` → `WorkflowyRecords.seals` →
`oc_seal_ledger.latest` → `ProgRecords.seals_latest`. Coverage reads only the registered feed
cursors, session cohorts read only their programs' Conductor tenures, and a read-only
`Room.session` shares one table census across schema probes. `oc_meta.open_meta` propagates
an unavailable engine store instead of substituting an in-memory store.

```mermaid
flowchart LR
    subgraph WRITERS["Single-Writer SQLite Producers (Zero Cross-Module Violations)"]
        MS["Meta.step (5 s, Store.write('meta'))<br/>dirty-set D + coverage_fingerprint change<br/>+ next_transition_at&lt;=now (pause.until, due_at, due_at+QUIET_GRACE)<br/>upserts changed meta_program_summaries · 0 churn on healthy heartbeats<br/>emits META_KINDS 'program.changed' on bundle change"]
        PR["W4-B ProgRecords (Store.write('prog'))<br/>emits PROG_KINDS (incl. seal_request_changed)"]
        ST["W4-A Seats Tenures (Store.write('seats'))<br/>emits SEATS_KINDS 'tenure.changed'"]
    end
    subgraph STORE["engine.sqlite3 (Indexed O(1) Query Surface)"]
        SUM[("meta_program_summaries<br/>PK handle · idx(is_running DESC, handle)<br/>coverage_fingerprint (semantic only)<br/>partial idx(next_transition_at)<br/>summary_json (0 json_extract)")]
        EV[("engine_events<br/>idx(kind, id) · RECORD_ONLY<br/>program.changed · prog.* · tenure.changed · seat.*")]
        MS --> SUM & EV
        PR & ST --> EV
    end
    subgraph ROOM["Room Facade (Store.reader · O(1) SQL Trace Guard · listing_revision DELETED)"]
        RP["Room.programs(handles/keyset · 1 read_snapshot)<br/>check semantic coverage_fingerprint first (0 stale positive fields)<br/>1 SQL page &lt;2 ms + &lt;5 s read-only overlay for un-folded prog.*/tenure.*<br/>&amp; due boundaries (pause.until, due_at, due_at+QUIET_GRACE)"]
        RC["Room.changes(since, limit, kinds)<br/>head cursor on 0 matches · reset on prune"]
        RS["Room.program(sessions=True) batched<br/>Room._session_data['fork_at']<br/>Meta._seals _SEALS_FAILED (LG-106)"]
        SUM --> RP
        EV --> RP & RC
    end
    subgraph APP["Manager App — Zero Request-Thread Drains · Zero meta.index · Zero PRAGMA data_version"]
        SB["SnapshotBuilder (background follower)<br/>Room.changes(PROGRAM_CARD_KINDS) → Room.programs(handles)<br/>0 drains on idle heartbeats · _EnginePauseCache DELETED"]
        OCP["OpenCodePrograms (background follower)<br/>Room.changes(SESSION_KINDS) · HTTP reads immutable snapshot"]
        VW["view_writer.managers → Room.sessions(kind='manager')<br/>server.py:3757 → Room.session['fork_at']"]
        RC --> SB & OCP
        RP --> SB
        RS --> VW
    end
```

## Where cost grows with programs and sessions

- `ClaudeList._membership` re-runs `universe()` over the whole evidence set and closes
  missing programs and ids via read-only `Room.program` / `Room.session` until closure,
  on any lap where a row changed.
- `/api/program-cards`: O(1) for an unchanged revision, otherwise at most 100 cores and
  their metadata per request. The one builder indexes evidence by core and reprojects
  only changed cores; its cost is shared by every page.
- `/api/opencode/programs`: drains read-only Room inventory and enriches from OpenCode
  HTTP pages of 500 for display evidence, retaining live sessions outside
  the selected age window. Native activity never overrides canonical work truth.
- `/api/opencode/activity` separately refreshes Room projections for live, shell-owning
  and cached inventory sessions from the local index, reusing each id's envelope until the
  session revision moves. Canonical idle parents may show
  best-effort waiting over active descendants; unknown projections never borrow native busy.
- Every follower's Room read is gated on `Room.listing_revision` (two index counters advanced
  by the writes a listing can show, never by an engine heartbeat), so an idle store costs a
  primary-key read, not a rebuild or a drain.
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
