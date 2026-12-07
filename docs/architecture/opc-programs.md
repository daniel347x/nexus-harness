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
        Poll["poll(): 600 ms tick, each read on its own clock,<br/>paused while the page or frame is hidden"]
        List["list(): Claude + Neon rows<br/>every 3 s, one in flight, since-delta"]
        OC["ocList(): OpenCode rows, 15 s"]
        Cards["loadProgramCards: 10 s, held revision;<br/>full reads walk 100-core pages before adoption"]
        Progress["loadProgramProgress: 10 s, selected cores only"]
        Favorites["opcMarks item-favorites: its own 10 s cadence with rev;<br/>full reads walk 200-entry pages before adoption"]
        Act["pollOpenCodeActivity: 2 s (running strip)"]
        Seal["loadSealScan: only when scan_as_of moves"]
        Hist["useSource(true): 📦 History pages, on switch"]
    end
    subgraph Server["App server (one process, every tab)"]
        CR["Handler._claude_route<br/>→ ClaudeFacade.sessions → ClaudeList.answer<br/>(snapshot + 10-min change log only)"]
        OR["Handler._opencode_route<br/>→ OpenCodePrograms.programs (8 s cache)<br/>/ .activity (1 s cache)"]
        PC["Handler._program_cards_route<br/>immutable snapshot by revision and page;<br/>unchanged envelope only when revision matches"]
        Builder["one program-cards-builder thread<br/>local card store, ★ SessionPins, seal ledger,<br/>evidence and Program Core pauses;<br/>rebuild changed cores, publish cards and seals together"]
        MF["Handler._marks_route → ItemFavoritesKind.read<br/>ItemStars.page: own index cache and revision,<br/>at most 200 entries and their retained notes"]
        PS["Handler._program_seal_route<br/>seal queue + SealScan state"]
        HR["Handler._history_route → HistoryArchive<br/>(local SQLite, no host)"]
    end
    Poll --> List --> CR
    Poll --> OC --> OR
    Poll --> Cards --> PC
    Poll --> Progress --> PC
    Builder --> PC
    Favorites --> MF
    Poll --> Act --> OR
    Seal --> PS
    Hist --> HR
```

A list GET never reads the host: it answers from `ClaudeList`'s immutable snapshot,
as a delta when its `since` token names the same instance inside the 10-minute log,
else as a paged full list (200 rows or 4 MiB per page, cursors held 120 s). An exact-row
GET (`executionId=` or `uuid=`) answers the newer of the snapshot's row and the lookup
table's; a row the snapshot lacks is the lookup lane's (below).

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

## The App's links to the host: the list follower and the lookup lane

```mermaid
flowchart TD
    Follower["ClaudeList: one 'claude-list-follower' thread per App server<br/>≤ 1 lap per second while a view was asked within 600 s;<br/>sleeps after 60 s without a request"]
    Lap["ClaudeList.follow (one lap)"]
    Health["health every 10 s"]
    Changes["Claude: changes(since=version, fields=summary, limit=100), paged"]
    Neon["Neon: antigravity(operation=changes, since, limit=200), paged"]
    Fill["_fill on a store change or a host 'questions' signal:<br/>list(role=Manager) · antigravity select role=Manager ·<br/>one list per view (_load_view: week, month, all, live)"]
    Members["_membership: universe() per view over all evidence;<br/>list(programs=[…]) / list(execution_ids=[…]) /<br/>antigravity select per missing id, until no new edge"]
    Activity["program_activity every universe_idle_scan_minutes"]
    Build["_build: changed rows only (ClaudeFacade._list_row),<br/>labels, publish one immutable snapshot + seq log"]
    Lane["ClaudeList.lookup, on the asking request: an exact row the snapshot lacks;<br/>list(execution_ids=[id]) or antigravity select by execution_id;<br/>one read per id at a time, at most 4 in flight across the App"]
    Table["lookup table (locked): read by exact-row answers;<br/>a row leaves once a published snapshot holds its id at its version"]
    Client["PaneHostClient.call: one method per fresh Unix socket,<br/>12 s budget, caller: app (R0, f8305a07)"]
    Host["Claude host (one core loop)"]

    Follower --> Lap
    Lap --> Health & Changes & Neon & Fill & Members & Activity
    Health & Changes & Neon & Fill & Members & Activity --> Client --> Host
    Lap --> Build
    Lane --> Client
    Lane --> Table
    Table -->|"_drain_lookups at each lap's start"| Build
```

Every browser tab, the desktop page and the phone frame share this one follower; the
browser's 3-second list read only reads its snapshot.
An exact-row lookup (one execution, such as a just-launched Manager's row) that the snapshot
lacks is read by the asking request itself, the lookup lane (P3 W2.6, `ClaudeList.lookup`):
one stored read, never a wait on the follower's lap. The row goes into a locked table that
exact-row answers read; each lap's start drains it into a build only where the follower's row
is older (a lower Neon card version, or none held: a Claude row carries no version until
W2.1's `card/1`, so it never displaces a held row). A lap can stretch from about a second to
minutes when the App is saturated; a lap of 30 s or more logs its wall and CPU time.

## OpenCode rows, cards and seals

```mermaid
flowchart LR
    Read["OpenCodePrograms._read (background)<br/>GET /api/session pages of 500 until unchanged,<br/>GET /api/session/active, Meta places batch;<br/>full scan when the last is older than universe_idle_scan_minutes"]
    Row["opencode_row: program, Conductor number,<br/>parent from typed launch metadata + Meta"]
    Universe["universe(): one membership rule:<br/>live or waiting · ★ or 📌 · unsealed activity<br/>inside idle_unsealed_days · the view's age window"]
    Scan["SealScan: every 30 min a niced child<br/>oc.sh seal --unsealed --json<br/>--root-cache PATH, last --changed-since MARK"]
    Roots["Child-owned seal-roots.json<br/>{program: {version, root, read_at}}<br/>write beside, then rename"]
    WF["Workflowy root reads: moved versions, missing entries,<br/>or programs not indexed by Program Core;<br/>full at start, daily, or unreadable Program Core / root file"]
    Judge["Every program rejudged each scan:<br/>fresh cards, seal ledger, session stars and clock"]
    OCS["OpenCode service :4096"]
    Meta["engine Program Core (Meta)"]

    OCS --> Read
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
  member, plus a periodic uncapped scan; `/api/opencode/activity` adds up to eight
  per-session message reads per refresh.
- `SealScan`: every 30 minutes, one local version read and all local status inputs; Workflowy root reads only for
  moved versions, missing entries or unindexed programs. A full scan reads every unsealed root at start, daily,
  or when Program Core or the root file cannot be read.
- Each list page is a deep copy of up to 200 rows or 4 MiB.

The rounds list has no route of its own: `conversation-rounds.js` paints it from the
conversation pages (`/api/claude/events`, lean) and the read marks
(`/api/marks/round-reads`). ★ on items (`/api/item-stars`, `ItemStars`) and ★ on
programs (`SessionPins`, joined into cards and `universe()`) are different stores.
