# The Manager App's Programs pane and its link to the Claude host

**Beacon tag:** `opc-programs` (this page). `opc-pane` remains the whole Manager App's
umbrella label. Related: `opc-host-callers` ([diagram](opc-host-callers.md): every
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
        CR["Handler._claude_route<br/>→ ClaudeFacade.sessions → ClaudeList.answer<br/>(snapshot + 10-min change log + reaping + card flags)"]
        CARDS["Handler._cards_route<br/>→ ClaudeList card map (<instance>.<rev>);<br/>foreign token at once, 503 on shutdown"]
         OR["Handler._opencode_route<br/>→ OpenCodePrograms.programs (8 s cache)<br/>/ .activity (1 s cache): native evidence + fresh Room projections"]
        PC["Handler._program_cards_route<br/>immutable snapshot by revision and page;<br/>unchanged envelope only when revision matches"]
        Builder["one program-cards-builder thread<br/>local card store, ★ SessionPins and every Room.programs page (including sealed);<br/>canonical turn_live, quiet_since, pause and lifecycle;<br/>rebuild changed cores, publish cards and seals together"]
        Truth["Room + session_card.assess<br/>phase, turn_live, settled and activity;<br/>process_kept is list availability only"]
        MF["Handler._marks_route → ItemFavoritesKind.read<br/>ItemStars.page: own index cache and revision,<br/>at most 200 entries and their retained notes"]
        PS["Handler._program_seal_route<br/>seal queue + SealScan state"]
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
Only the builder joins local evidence, never a request thread.
Program cards implementation: `1d4dbaf5` (P3 W2.4; [ap:CNEDRD]).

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
    Health["health every 10 s"]
    Changes["Claude: changes(since=version, fields=summary, limit=100), paged"]
    Neon["Neon: antigravity(operation=changes, since, limit=200), paged"]
    Cards["_sync_cards (P3 W2.1): watched card/1 map ({session: card}, 600 s);<br/>seat_turn.changes(cursor, ids=…, hold_s=0) per store reusing drained Neon<br/>and quiet Claude changes (+ read-only engine index for OpenCode);<br/>newly entering idle id read once with seat_turn.card(id, fresh_if_stale=False)"]
    Fill["_fill on a store change or a host 'questions' signal:<br/>list(role=Manager) · antigravity select role=Manager ·<br/>one list per view (_load_view: week, month, all, live)"]
    Members["_membership: universe() per view over all evidence;<br/>list(programs=[…]) / list(execution_ids=[…]) /<br/>antigravity select per missing id, until no new edge"]
    Activity["program_activity every universe_idle_scan_minutes"]
     Project["_refresh_projections: every held row each lap,<br/>Room.session(index_only=True), no host fallback;<br/>canonical changes dirty rows even when host bytes stay identical"]
     Build["_build: projected records for live membership, order and successors;<br/>changed display rows, immutable snapshot + seq log + cards/card_rev"]
    Lane["ClaudeList.lookup (P3 W2.6 + W2.1), on the asking request:<br/>seat_turn.card(id, fresh_if_stale=False) (Claude session(fields=card),<br/>Neon antigravity(operation=card), OpenCode engine index);<br/>integer card/1 versions; one read per id at a time, at most 4 in flight"]
    Table["lookup table (locked): read by exact-row and card answers;<br/>a row leaves once a published snapshot holds its id at its card/1 version or later"]
    Client["PaneHostClient.call: one method per fresh Unix socket,<br/>12 s budget, caller: app (R0, f8305a07)"]
    Host["Claude host (one core loop + Reader)"]
    Engine["engine Store.reader (read-only SQLite, OpenCode cards)"]

    Follower --> Lap
    Lap --> Health & Changes & Neon & Cards & Fill & Members & Activity
    Health & Changes & Neon & Cards & Fill & Members & Activity --> Client --> Host
    Cards --> Engine
     Lap --> Project --> Build
    Lane --> Client
    Lane --> Engine
    Lane --> Table
    Table -->|"_drain_lookups at each lap's start"| Build
```

Every browser tab, the desktop page and the phone frame share this one follower; the
browser's 3-second list read only reads its snapshot, and server session-state routes
(`/api/claude/state`, `/api/claude/target`, `target_info`, `manager_operation` identity,
`_agy_context` checks) read the snapshot's watched `card/1` map with zero host `state`
polls (P3 W2.1 + W2.2). On a quiet lap, `_sync_cards` reuses the follower's already-drained
Neon `changes` and quiet Claude `changes` envelopes, so a quiet lap stays one `changes`
request per host backend (plus a local read-only SQLite check when OpenCode sessions are
watched). An exact-row lookup (one execution, such as a just-launched Manager's row) that
the snapshot lacks is read by the asking request itself, the lookup lane (P3 W2.6 + W2.1,
`ClaudeList.lookup`): one stored `seat_turn.card` read, never a wait on the follower's lap.
Both Claude and Neon lookup entries carry integer `card/1` versions, so the same version
rule applies to both: the locked table is drained at each lap's start only where the
follower's held card/row is older, and a table row retires only once a published snapshot
holds that id at its version or later. A lap can stretch from about a second to minutes
when the App is saturated; a lap of 30 s or more logs its wall and CPU time.
Room projection refreshes do not advance the host observation timestamp. Closed collected
Managers display as sleeping; other closed or ended Managers display as ended, with
same-workspace live successor metadata drawn from projected records.

## OpenCode rows, cards and seals

```mermaid
flowchart LR
    Read["OpenCodePrograms._read (background)<br/>Room program and session inventory;<br/>native rows retain display evidence only"]
    Row["opencode_row: program, Conductor number,<br/>parent from typed launch metadata + Meta"]
    Universe["universe(): one membership rule:<br/>live or waiting · ★ or 📌 · unsealed activity<br/>inside idle_unsealed_days · the view's age window"]
    Scan["SealScan: every 30 min a niced child<br/>oc.sh seal --unsealed --json<br/>--root-cache PATH, last --changed-since MARK"]
    Roots["Child-owned seal-roots.json<br/>{program: {version, root, read_at}}<br/>write beside, then rename"]
    WF["Workflowy root reads: moved versions, missing entries,<br/>or programs not indexed by Program Core;<br/>full at start, daily, or unreadable Program Core / root file"]
    Judge["Every program rejudged each scan:<br/>fresh cards, seal ledger, session stars and clock"]
    OCS["OpenCode service :4096"]
    Meta["Room.programs / sessions(running=True)<br/>unknown stays unknown; resident done is not working"]

    OCS -->|"display evidence"| Read
    Meta --> Read
    Read --> Row --> Universe
    Scan --> Roots
    Meta -->|"read-only program versions"| Scan
    Scan --> WF
    Roots --> Judge
    WF --> Judge
    Judge --> Seal2["seal queue / ⏳ 🔓 filters"]
```

W2.7's delta from base `6a9e1839` is recorded in [ap:7CJ1T2], including the landed commit and fixture evidence.
The pane keeps only MARK and the final status rows; the seal child owns the root-read file under
`$XDG_STATE_HOME/opencode-companion/pane/` (`~/.local/state` when unset).

## Where cost grows with programs and sessions

- `ClaudeList._membership` re-runs `universe()` over the whole evidence set and asks the
  host for missing programs and ids until closure, on any lap where a row changed.
- `/api/program-cards`: O(1) for an unchanged revision, otherwise at most 100 cores and
  their metadata per request. The one builder indexes evidence by core and reprojects
  only changed cores; its cost is shared by every page.
- `/api/opencode/programs`: walks OpenCode sessions in pages of 500 until an unchanged
  member for display evidence and joins Room inventory, retaining live sessions outside
  the selected age window. Native activity never overrides canonical work truth.
- `/api/opencode/activity` separately refreshes Room projections for live, shell-owning
  and cached inventory sessions from the local index. Canonical idle parents may show
  best-effort waiting over active descendants; unknown projections never borrow native busy.
- `SealScan`: every 30 minutes, one local version read and all local status inputs; Workflowy root reads only for
  moved versions, missing entries or unindexed programs. A full scan reads every unsealed root at start, daily,
  or when Program Core or the root file cannot be read.
- Each list page is a deep copy of up to 200 rows or 4 MiB.

The rounds list has no route of its own: `conversation-rounds.js` paints it from the
conversation pages (`/api/claude/events`, lean) and the read marks
(`/api/marks/round-reads`). ★ on items (`/api/item-stars`, `ItemStars`) and ★ on
programs (`SessionPins`, joined into cards and `universe()`) are different stores.
