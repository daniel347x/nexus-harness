# The Desk's ruling store, read paths, and sibling scan patterns

**Beacon tags:** `opc-desk-rulings` (this focused slice: the Desk ruling store's writers, readers,
caches, run-folder scans, and sibling full-scan/subprocess-per-record paths in the memory data
layer), beside `opc-memory` ([memory stores](opc-memory.md), [Desk start & commands](opc-desk.md)),
`opc-export` ([nexus-data lock](opc-export.md)), and `opc-desk-delivery`.
**Drawn from:** `main` at `81c49bb6` (which includes `[ap:75PI5Q]`'s near-term read patch
`83f0d5cf`). This is the architecture as it exists today, faults included; it draws no planned fix.
**Scope:** where Desk rulings are written and stored, every caller that reads or mutates them,
how the 801 `git show` incident happened before `83f0d5cf`, what `83f0d5cf` changed versus left
intact, what the memory's own `index.sqlite3` already holds for Level 5, and every remaining
scan-everything or subprocess-per-record read in the Desk/memory data layer.

Live scale verified read-only on 2026-12-07 (~08:18 EST):
- `nexus-data` HEAD `bff8b56b2`: **811 committed rulings** across 6 day folders (`2026/12/02`–`2026/12/07`,
  growing ~150–200/day, **5.95 MiB** working-tree bytes), **21 claim topic files** (251 claims),
  `desk-modes.yaml`, `horizon.md`, `README.md`.
- `~/.local/state/opencode-companion/memory/`: **408 Desk run folders** (`desk/runs/DK-*/run.json`,
  growing ~70–100/day, never pruned), `ingest.log` (**21.8 MiB**, 1,343 lines, never rotated), `counters.json`.
- `~/.cache/opencode-companion/memory/`: `desk-rulings.sqlite3` (**7.18 MiB**, added by `83f0d5cf`)
  and `index.sqlite3` (**2.53 GiB**, converted `schema_version=2`, `auto_vacuum=2`, WAL, 811 L5 docs).
- Active cards at 08:18 EST: **2** (`1` `to-dan`, `1` `to-manager`) out of 811 total rulings.

## Four overlapping stores for ruling state today

```mermaid
flowchart TB
    subgraph WRITERS["Desk and memory writers"]
        RULE["oc_desk.cmd_rule<br/>allocate -> commit -> steer -> run.json -> ingest_level5"]
        FIN["oc_desk.cmd_finish + sync_receipts<br/>per-item repo.show under writer.lock"]
        FATE["oc_desk.cmd_fate (close/confirm/overrule/wipe)<br/>ruling_id lookup -> locked repo.show + commit"]
        EXP["oc_desk.cmd_explain + _ExplainCard<br/>408-run glob or ruling_id -> locked report merge"]
        MAIN["oc_desk.main pre-write hook<br/>globs all 408 desk/runs/DK-*/run.json<br/>before every write command"]
        CLM["claims.cmd_claim_add / _change_claim / horizon<br/>read_topics: 1 git show per topic file (x2 in writer.lock)"]
    end

    WL[("writer.lock<br/>.git/nexus-export/<br/>shared with oc-export.timer & git gc<br/>2 s poll, 900 s timeout, dropped on Busy")]
    CL[("counters.json.lock<br/>+ ls-tree & 9P glob per rule")]

    subgraph S1["Store 1 · Authoritative record (nexus-data Git on /mnt/e 9P)"]
        RMD["memory/rulings/YYYY/MM/DD/DR-*.md<br/>811 Markdown+YAML files (5.95 MiB)"]
        CMD["memory/claims/*.md (21 topic files)<br/>desk-modes.yaml, horizon.md"]
    end

    subgraph S2["Store 2 · Local run state (~/.local/state/.../memory/, ext4)"]
        RUNS["desk/runs/DK-*/run.json + cards.json<br/>408 folders, unbounded, never pruned"]
        CNT["counters.json"]
        ILOG["ingest.log (21.8 MiB, unbounded)"]
    end

    subgraph S3["Store 3 · Lazy read-time ruling cache (~/.cache/.../memory/, ext4, added by 83f0d5cf)"]
        RCACHE[("desk-rulings.sqlite3 (7.18 MiB, WAL)<br/>keyed by HEAD:memory/rulings tree SHA + blob SHA<br/>indexes: (outcome, state), (day) only<br/>no program/run/written_ts index; 2 s lock fallback")]
    end

    subgraph S4["Store 4 · Derived search index (~/.cache/.../memory/, ext4)"]
        IDX[("index.sqlite3 (2.53 GiB, WAL, schema v2, auto_vacuum=2)<br/>docs(level=5): 811 rows, meta_json minus notes<br/>chunks/fts_l5/vec/edges; 730d retention<br/>open_index opens RW + PRAGMA incremental_vacuum")]
    end

    subgraph READERS["Ruling readers"]
        CARDS["cmd_cards (--open)<br/>cards + active filter"]
        SETTLED["cmd_settled (--since)<br/>since_day + WITHOUT_DAN"]
        HIST["cmd_history (--since | --id)<br/>+ _report_view 9P lead.json probes"]
        APP["Manager App: DeskHistory<br/>oc.sh desk history --json (90 s cap, 15 s cache)"]
        L5ING["l45_files.ingest_rulings<br/>GitRead pinned SHA diff + cat-file --batch"]
        MEM["oc.sh mem search / show / walk<br/>+ desk_records.evaluate quote check"]
    end

    MAIN -->|"reads all 408 run.json"| RUNS
    MAIN -->|"unsynced finished"| FIN
    RULE --> CL --> CNT
    RULE -->|"ls-tree + 9P glob"| RMD
    RULE -->|"MemoryWriter.commit"| WL --> RMD
    RULE --> RUNS
    RULE -->|"sync child up to 900 s"| L5ING
    FIN --> WL
    FIN --> RUNS
    FATE --> WL
    EXP -->|"backlog: all 408 run.json"| RUNS
    EXP --> WL
    CLM -->|"42 git show under lock"| WL --> CMD

    CARDS --> RCACHE
    SETTLED --> RCACHE
    APP --> HIST --> RCACHE
    RCACHE -.->|"tree SHA miss: ls-tree + cat-file --batch<br/>+ CSafeLoader YAML parse + SQLite write"| RMD
    HIST -.->|"ruling_id: ls-tree day + 1 git show"| RMD
    FATE -.->|"ruling_id: ls-tree day + 1 git show"| RMD
    FIN -.->|"paths=: ls-tree + cat-file --batch"| RMD
    EXP -.->|"ruling_id or per-item Repo.show"| RMD
    L5ING -->|"15-min timer or ingest_level5<br/>skips silently if ingest.lock held"| IDX
    L5ING -.->|"pinned commit diff"| RMD
    MEM -->|"open_index RW + incremental_vacuum"| IDX
    RULE -->|"evaluate quote check"| IDX
```

## Write and read sequence (current `main` at `81c49bb6`)

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller (Desk seat, Manager, App)
    participant D as oc_desk.py
    participant S as desk/runs/DK-* (408 folders)
    participant W as MemoryWriter + writer.lock
    participant G as nexus-data Git (/mnt/e 9P)
    participant RC as desk-rulings.sqlite3 (cache)
    participant I as index.sqlite3 (2.53 GiB, v2)

    Note over C,I: Write path (desk rule)
    C->>D: oc.sh desk rule --run DK-... --file draft.yaml
    D->>S: main() globs and parses all 408 run.json files
    D->>I: open_index() RW + commit() -> PRAGMA incremental_vacuum
    D->>G: allocate(): ls-tree day folder + 9P glob under counters.json.lock
    D->>W: MemoryWriter.commit (2 s poll up to 900 s; intent written only after lock)
    W->>G: write DR-*.md, git add, git commit
    D->>C: oc_steer delivery, write receipt to run.json
    D->>I: ingest_level5 child (oc.sh mem ingest --levels 5, up to 900 s; skips if ingest.lock held)

    Note over C,I: Read path (desk cards --open / settled / history)
    C->>D: oc.sh desk cards --open
    D->>G: rev-parse HEAD:memory/rulings (tree SHA)
    alt tree SHA matches cache meta (one WAL read snapshot)
        D->>RC: SQL SELECT on (outcome, state) or (day)
    else tree SHA changed (every new ruling, fate, sync or report commit)
        D->>G: git ls-tree -r -z <tree> (exact sampled tree SHA)
        D->>G: git cat-file --batch for changed blob SHAs (outside write lock)
        D->>RC: BEGIN IMMEDIATE: reconcile live rows + UPSERT/DELETE + update tree SHA + SELECT
    end
    Note over D,RC: On SQLite 2 s lock error or missing cache_dir: falls back to uncached ls-tree + cat-file --batch of all matching rulings
```

## Origin of the 801 `git show` incident (pre-`83f0d5cf`)

1. **Born as an O(N) subprocess loop (`a45f61a4`, 2026-12-02 06:47 EST).** The initial Desk commit
   wrote `ruling_files()` (`git ls-files -- memory/rulings/**/*.md`) and `read_rulings()` as a
   three-line list comprehension running `git show HEAD:<path>` once per file. At birth there were
   fewer than 30 rulings, so the O(N) loop was invisible.
2. **Narrow selectors were bolted on for one caller only (`9cc9f9af` Dec 2, `56e943bb` Dec 3).**
   `since_day` and `ruling_id` were added to `read_rulings()` for `cmd_history` and the Manager
   App's single-ruling view (`GET /api/desk/history?id=…`). None of the four existing callers were
   updated:
   - `cmd_cards` called `read_rulings(cfg)` with no selector (all 801 rulings to find 1 open card).
   - `cmd_settled` called `read_rulings(cfg)` with no selector even though it had `--since 24h`.
   - `cmd_fate` (`desk close|confirm|overrule|wipe`) called `read_rulings(cfg)` with no selector to
     find one ruling ID, then discarded the parsed dict and re-read it via `repo.show(path)`.
   - `cmd_finish` called `read_rulings(cfg)` with no selector to find the current run's rulings even
     though `run.json` already carried every `item["path"]` and `sync_receipts` had just read them.
3. **Failure at 801 files (`95a5d8ae`, 2026-12-07).** On WSL `/mnt/e` (9P), 801 `git show`
   subprocesses exceeded both 15 s and 90 s timeouts (`exit 124`, zero output) for `desk cards --open`
   and `desk settled` in Manager-Session-375 (`[ap:Y593N2]` §2), and hung `desk close DR-20261207-124`
   in Manager-Session-376 until killed.
4. **What `[ap:75PI5Q]` (`83f0d5cf`, 2026-12-07 08:16 EST) fixed vs left intact.** `83f0d5cf`
   eliminated the per-file `git show` loop inside `read_rulings()`, narrowed `cmd_fate` (`ruling_id=`),
   `cmd_finish` (`paths=`), and `cmd_settled` (`since_day=`), switched YAML loading to `CSafeLoader`,
   and added a fourth store — the lazy read-time SQLite cache `desk-rulings.sqlite3`. It was scoped
   strictly to `read_rulings()` and deliberately did **not** change how rulings are stored, written,
   locked, or indexed, nor did it address the sibling scan/subprocess-per-record patterns below.

## Every caller of Desk rulings (at `81c49bb6`)

| Caller | File & symbol | Selector & current path | Underlying I/O today |
|---|---|---|---|
| `desk cards [--open]` | `scripts/oc_desk.py:cmd_cards` | `read_rulings(outcomes=CARDS, states=('active',) if open, exclude_states=('wiped',))` | `git rev-parse HEAD:memory/rulings` + `desk-rulings.sqlite3` (on tree miss: `ls-tree` + `cat-file --batch` + YAML parse + SQLite write; on 2 s lock error: uncached full batch) |
| `desk settled [--since]` | `scripts/oc_desk.py:cmd_settled` | `read_rulings(since_day=…, outcomes=WITHOUT_DAN, exclude_states=('wiped',))` | Same as `cmd_cards`, filtered by `day >= since_day`, then exact `written.at >= cutoff` in Python |
| `desk history [--since\|--id]` | `scripts/oc_desk.py:cmd_history` | `--id`: `read_rulings(ruling_id=…)` (1 day `ls-tree` + 1 `git show`). `--since`: cached `read_rulings(since_day=…, errors=…)` | Plus `_report_view` per ruling with `report`: filesystem `is_dir`/`is_file`/`lead.json` read on `/mnt/e` 9P |
| Manager App Desk sheet | `transcription-pane/desk_history.py:DeskHistory` | Spawns `oc.sh desk history --json --since 1h\|6h\|24h\|7d\|0` or `--id` | 90 s child timeout, 15 s in-memory reuse per key; `explain` clears all cache keys |
| `desk finish` | `scripts/oc_desk.py:cmd_finish` | `sync_receipts` (per-item `repo.show` under `writer.lock`), then `read_rulings(paths=run_paths)` + fallback `ruling_id=` for extra `cards.json` ids | `ls-tree` + `cat-file --batch` for run's paths (already just read in `sync_receipts` one line earlier) |
| `desk close\|confirm\|overrule\|wipe` | `scripts/oc_desk.py:cmd_fate` | `read_rulings(ruling_id=…)` outside lock, then `repo.show(path)` inside `MemoryWriter.commit` | 1 day `ls-tree` + 2 `git show` calls + `writer.lock` wait up to 900 s |
| `desk explain [IDs]` | `scripts/oc_desk.py:cmd_explain` | Explicit IDs: `read_rulings(ruling_id=…)` + `visit` `Repo.show` + `persist` `repo.show`. No args: scans all 408 `run.json` + per-item `Repo.show` | Up to 3 `git show` calls per card + full run-folder scan in backlog mode |
| Memory L5 ingest | `scripts/memory/l45_files.py:ingest_rulings` | `GitRead(nexus_data)`: `git diff --name-only l5_commit..HEAD -- memory/rulings` + `cat-file --batch` | Writes `docs(level=5)`, `chunks`, `fts_l5`, `edges` into 2.53 GiB `index.sqlite3` under `ingest.lock`; strips `notes` out of `meta_json` |
| Memory selftest | `scripts/oc_mem.py:cmd_selftest` | `SELECT key, meta_json FROM docs WHERE level=5 AND state!='wiped'` | Loads all 811 L5 rows + per-row `SELECT 1 FROM edges` |

## What `index.sqlite3` already holds for Level 5 (and why it is not the ruling store today)

`index.sqlite3` (`docs WHERE level=5`) already holds all 811 rulings (`key = 'ruling:DR-…'`,
`state`, `program`, `path`, `event_ts`, `modified_ts`, `title`, and `meta_json` containing every
YAML field: `id`, `outcome`, `state`, `question`, `ruling`, `recommend`, `written`, `item`, `sent`,
`fate`, `attention`, `show_dan`, `report`, `rests_on`, `bar`, `bar_met`, `gate1`, `grill`, `waiting`,
`undoable`, `see_also`), plus grill notes rendered as `chunks` rows. It cannot serve authoritative
Desk reads today for four structural reasons:
1. **Asynchronous and skippable:** `cmd_rule`'s `ingest_level5` child skips silently if `ingest.lock`
   is held by the 15-min timer; `cmd_fate`, `sync_receipts`, and `cmd_explain` do not update it at all.
2. **Lossy projection:** `ruling_document` strips `notes` out of `meta_json` (turning them into
   stamp-stripped text chunks), and `docs` has no indexed columns for `outcome`, `run`, `report`, or
   `show_dan`.
3. **Retention-windowed cache:** L5 documents are pruned from `index.sqlite3` after 730 days
   (`retention_days["5"] = 730`), and the file is a 2.53 GiB rebuildable vector/FTS cache in `~/.cache/`.
4. **Write-lock contention on open:** `store.open_index` opens it read-write and calls `commit()` →
   `PRAGMA incremental_vacuum` on every reader open (live `schema_version=2`, `auto_vacuum=2`).

## Every other full-scan and subprocess-per-record pattern in the Desk/memory data layer

The 801 `git show` loop was one instance of a wider structural pattern across `oc_desk.py`,
`scripts/memory/`, and `oc_mem.py`: treating a Git tree on `/mnt/e` (9P) or an unbounded flat folder
of JSON files as a queryable operational database.

| # | File & symbol | Pattern / defect | Live scale (2026-12-07) | Structural consequence |
|---|---|---|---|---|
| 1 | `scripts/memory/claims.py:read_topics`, `cmd_claim_add`, `_change_claim`, `cmd_claims_list`, `cmd_claims_horizon`, `_start_run` | `repo.ls_files("memory/claims/")` then **one `git show HEAD:<rel>` subprocess per topic file**. `cmd_claim_add` loops **twice inside `writer.lock`** (once in `read_topics`, once again lines 293–294 to allocate `CLM-YYYYMMDD-NNN`). `_change_claim` reads outside `writer.lock` and writes without re-reading (TOCTOU lost update). | 21 topic files (251 claims) → **42 `git show` subprocesses while holding `writer.lock`** on every `claim add` | Exact same O(N) subprocess loop as pre-`83f0d5cf` `read_rulings`, amplified because it holds the global export `writer.lock` |
| 2 | `scripts/oc_desk.py:main` (lines 1741–1744) | Before **every writing Desk command** (`run`, `rule`, `ask-proxy`, `finish`, `explain`, `mode` set, `close`/`confirm`/`overrule`/`wipe`) by a Desk/Manager/terminal caller: globs and `json.loads` **every `desk/runs/DK-*/run.json` ever written**. | **408 `run.json` files** (~70–100/day, no retention) | O(R) disk scan before every write; any old unsynced run stalls the next `desk run` or `desk close` behind `writer.lock` |
| 3 | `scripts/oc_desk.py:cmd_explain` backlog mode (lines 1369–1385) + `_ExplainCard.visit`/`persist` | No-arg backlog scans **all 408 `run.json` files**, then spawns **one `Repo.show` (`git show`) per item** of enrolled runs; `visit` + `persist` spawn 2 more `git show` calls per card. | 408 runs, unbounded | O(R) run scan + O(items) `git show` subprocesses |
| 4 | `scripts/oc_desk.py:sync_receipts` (lines 852–855) | Loops over `run["items"]` calling **`repo.show(item["path"])` (1 `git show` per item) while holding `writer.lock`**. | 1–N items per batch | Holds global `writer.lock` across N `git show` subprocesses on `/mnt/e` 9P |
| 5 | `scripts/oc_desk.py:allocate` (lines 98–111) | Under `counters.json.lock`: every `desk rule` runs `git ls-tree` on the day folder **plus** `/mnt/e` 9P `folder.glob("DR-*.md")`; cold-start `"desk"` runs `git grep` over all rulings **plus** `folder.rglob("*.md")` reading every file on `/mnt/e`! | 127–206 files/day; 811 files on cold-start | Unbounded 9P working-tree walk under exclusive counter lock |
| 6 | `scripts/oc_desk.py:proxy_context` (lines 1551–1553) | Runs `git ls-files -- programs/**/*--{core}--*/CARD.md quick/**/*--{core}--*/CARD.md` over the entire `nexus-data` Git index. | Whole `nexus-data` index (~90k files/yr) | Scans entire Git index on every Grill Me proxy start |
| 7 | `scripts/oc_desk.py:cmd_rule` → `ingest_level5` (lines 466–469, 559–563) | Spawns synchronous `oc.sh mem ingest --levels 5 --no-embed` (900 s timeout) after every ruling; opens 2.53 GiB `index.sqlite3` RW, then tries `ingest.lock` non-blocking and silently skips when the 15-min timer runs. | Every `desk rule` (~150–200/day) | Blocks `desk rule` on derived indexing yet still loses freshness during timer ingest |
| 8 | `scripts/memory/claims.py:_previous_runs` (lines 548–551) | Globs and `json.loads` **every `claims/runs/CW-*/run.json` ever written**, solely to inspect `previous[0]`. | Grows 1/day forever | O(days) file scan to read 1 newest run |
| 9 | `scripts/oc_mem.py:status_data` (lines 338–343) | `log.read_text().splitlines()[-10:]` reads the **entire append-only `ingest.log`** into memory to return the last 10 lines. | **21.8 MiB** (1,343 lines, unbounded) | Linear RAM/I/O growth on every `oc.sh mem status` |
| 10 | `scripts/memory/store.py:open_index` + `Index.commit` (lines 122–165) | Every reader opens 2.53 GiB `index.sqlite3` **read-write** and calls `commit()` → `PRAGMA incremental_vacuum` (a write lock!). Live DB is now converted (`schema_version=2`, `auto_vacuum=2`), superseding `opc-memory.md`'s older observation. | 2.53 GiB DB, every search & Desk quote check | Readers block up to 10 s behind 15-min ingest and fail with `index cannot be opened` |
| 11 | `scripts/memory/search.py:attach_context` (lines 291–297) | For **each returned L1 hit**, scans **every L4 claim** (`SELECT key,event_ts,meta_json FROM docs WHERE level=4`) and runs per-claim `edges` + `chunk_by_ref` queries (N+1). | 251 claims × up to 8 L1 hits (unbounded) | O(hits × claims) SQLite queries on every L1 search |
| 12 | `scripts/memory/vectors.py:source` / `level_matrix` / `build_matrix` | Single global `vec_generation` (40,155) invalidates cached `.npy` matrices across all levels on any document replacement or embed; the next search rebuilds every queried level's matrix inline from SQLite. | 2.53 GiB index, 6 levels | Read-path latency spikes proportional to full level size |
| 13 | `scripts/oc_desk.py:_report_view` (lines 1032–1068) | Called per ruling with a `report` field in `cmd_history --json`; executes `/mnt/e` 9P `is_dir()`, `is_file()`, `read_json(lead.json)` and falls back to `oc_export.artifact_dir` walk. | 1+ 9P stats/reads per explained card | O(explained cards in window) synchronous 9P filesystem I/O |
| 14 | `scripts/oc_desk.py:_read_rulings_cached` (lines 656–766, added by `83f0d5cf`) | Cache is maintained **lazily at read time**, not at write time. Every ruling write invalidates `HEAD:memory/rulings`, pushing `ls-tree` + `cat-file --batch` + YAML parse + SQLite write onto the next reader; lacks indexes on `program`, `run`, `written_ts`, `show_dan`, `report`. | 811 rulings, 7.18 MiB cache | Fourth copy of ruling state; misses on every single Desk commit; 2 s lock contention silently falls back to uncached batch |
| 15 | `scripts/oc_export.py:export_unit` / `journaled_removals` (lines 575, 626–631) | Inside `writer.lock`: runs `repo.show(f"{path}/README.md")` per folder and `git grep` + `repo.show(path)` per deleted node. | All exported folders/deletes | Extends `writer.lock` hold time that Desk/claim writers queue behind |

## The fix as built, per call

`[ap:75PI5Q]` landed in two commits now on `origin/main`: Leg 1 **`83f0d5cf`** (`[ap:BZ3HWQ]`, 2026-12-07 08:16 EST) and Leg 2 **`28a3a303`** (`[ap:3XQLMF]`, 2026-12-07 08:47 EST, tree `08012387`). Both touch only `scripts/oc_desk.py`, `scripts/memory/formats.py`, tests and docs.

**What it changed.** `83f0d5cf` replaced the per-file `git show` loop in `read_rulings()` with single-process `git ls-tree -r -z` + `git cat-file --batch` by blob SHA, narrowed `cmd_fate` (`ruling_id=`), `cmd_finish` (`paths=`), and `cmd_settled` (`since_day=`), switched `formats.py` to `CSafeLoader`, and added the read-time SQLite cache `desk-rulings.sqlite3` (`_read_rulings_cached`, `version="1"`). `[ap:3XQLMF]` `## Task` then identified — and `## Result` confirmed and reproduced — three cache-generation consistency races at `83f0d5cf`: (1) single-reader `HEAD` drift between `rev-parse HEAD:memory/rulings` (`T0`) and `ls-tree HEAD -- memory/rulings` (`T1`), stamping `T0` onto `T1`'s rows; (2) two concurrent readers computing deltas outside any write lock so the slower reader overwrote `T1` with a mixed `T0+T1` cache stamped `T0`; and (3) unsynchronized warm reads and post-commit `SELECT` under Python `sqlite3`'s default `isolation_level=""`, splitting `meta`/`rulings` or `rulings`/`parse_errors` across generations. `28a3a303` repaired those three races by pinning `_ls_ruling_blobs` to the exact sampled `<tree>` SHA (and pinning `HEAD` for `paths=` > 200), executing warm reads in one `BEGIN … COMMIT` WAL snapshot (`isolation_level=None`), reconciling live cache rows and querying inside one `BEGIN IMMEDIATE` transaction (with newer-`HEAD` adoption and missing-blob rollback/refetch), and bumping `_RULINGS_CACHE_VERSION` to `"2"`.

**What it still does per call as `N` (total rulings ever written) grows** (`scripts/oc_desk.py:_read_rulings_cached`, `read_rulings`, lines 578–979 at `28a3a303`):

| Read path | Callers | Exact steps executed | Growth with `N` (total rulings ever written) |
|---|---|---|---|
| **Warm hit** (`_try_warm_read`, lines 695–725) | `cmd_cards`, `cmd_settled`, `cmd_history --since` when `meta.tree == HEAD:memory/rulings` | 1 `git rev-parse --verify -q HEAD:memory/rulings` → SQLite open (`timeout=2`, `isolation_level=None`) → single WAL read snapshot checking `meta(version, repo, tree)` + `_query_cached_rulings` (`SELECT path, record_json … ORDER BY path`) + `json.loads` per returned row. | `cmd_cards --open`: `O(k_open + log N)` via `rulings_outcome_state`. `cmd_settled` / windowed `cmd_history`: `O(k_window + log N)` via `rulings_day` (plus any `day IS NULL` rows). Unfiltered `cmd_cards`: `O(k_cards)`. `cmd_history --since 0`: `O(N)` scan + JSON decode. No index on `program`, `run`, `written_ts`, `show_dan`, or `report`. |
| **First read after any ruling commit** (tree SHA miss, lines 790–907; triggered by every `desk rule`, `desk fate`, `sync_receipts`, or `desk explain` commit) | Same callers after any commit under `memory/rulings` | (1) `git rev-parse HEAD:memory/rulings` (`O(1)`); (2) `_try_warm_read` runs `SELECT path, blob FROM rulings` into `hint_cached` (line 713, **full-table scan #1**); (3) `_ls_ruling_blobs(nexus, tree=tree)` runs `git ls-tree -r -z <tree>` and parses every committed `.md` entry; (4) diffs all `N` entries vs `hint_cached` in Python; (5) one `git cat-file --batch` + `CSafeLoader` parse + `json.dumps` for `k_changed` blobs (`k_changed = N` on cold fill or version bump, regardless of caller filters); (6) inside `BEGIN IMMEDIATE` (holding the write lock), runs `SELECT path, blob FROM rulings` AGAIN (line 850, **full-table scan #2**), computes `missing`, `removed`, and `upserts` across all `N` entries (lines 852–872), writes changed rows, stamps `meta.tree` (or **deletes** `meta.tree` on line 880 if `parse_errors` is non-empty, forcing a permanent miss on every subsequent call), queries and commits; (7) loops all `N` `entries` (line 897) to collect `parse_errors`. | **`O(N)` on every commit-invalidated read** (hundreds of times/day): 1 full `ls-tree` over all `N` ruling paths + **2 full SQLite `rulings` table scans** + 3 in-lock `O(N)` Python diffs + `O(k_changed)` blob fetch/parse. Cold cache fill is `O(N)` blobs + `O(N)` YAML parses + `O(N)` inserts. |
| **Fallback on 2 s SQLite lock error or missing cache** (lines 775–889 → 961–979) | Same callers whenever `_read_rulings_cached` returns `None` (no `cache_dir`, outer handler catches `sqlite3.Error` past 2 s, `OSError`, or `JSONDecodeError`; plus local `json.dumps` `TypeError` inside `_fetch_ruling_blobs` returning `False` — other `TypeError`s propagate) | `_ls_ruling_blobs(nexus)` runs `git ls-tree -r -z HEAD -- memory/rulings`, filters `since_day` in Python, runs one `git cat-file --batch` for all surviving blobs, YAML-parses each with `CSafeLoader`, and filters in Python. | **`cmd_cards --open` (`since_day=None`): `O(N)` blob bytes + `O(N)` YAML parses** over all history. Windowed `cmd_settled`/`cmd_history`: `O(N)` `ls-tree` + `O(k_window)` blob reads/parses. |
| **`ruling_id=`** (lines 942–960) | `cmd_fate`, `cmd_explain` explicit IDs, `cmd_history --id`, `cmd_finish` extra `cards.json` IDs | Bypasses `_read_rulings_cached`; extracts `YYYY/MM/DD` from `DR-YYYYMMDD-NNN`, runs `git ls-tree -r --name-only HEAD -- memory/rulings/YYYY/MM/DD/`, then one `git show HEAD:<path>` + YAML parse. | **`O(d)`** where `d` is rulings on that one day (~150–200/day); does not grow with total history `N`. |
| **`paths=`** (lines 633–642, 961–966) | `cmd_finish` (item paths from `run.json`) | Bypasses `_read_rulings_cached`; deduplicates `k` paths, pins `HEAD` when `k > 200`, runs `git ls-tree -r -z <rev> -- <chunk>` in 200-path chunks, then one `git cat-file --batch` + YAML parse for those `k` blobs. | **`O(k)`** in the run's item count; does not grow with total history `N` (repeats reads just done per-item in `sync_receipts`). |

**Measurements on real `nexus-data` (read-only; `[ap:BZ3HWQ]` `## Result` and `[ap:3XQLMF]` `## Result`):**
- **Before (`95a5d8ae`, 809 rulings, `oc.sh`):** `desk cards --open` **95.11 s**, `desk settled` **154.68 s** (15 s and 90 s `exit 124` timeouts in Manager-Session-375 `[ap:Y593N2]` §2).
- **Leg 1 (`83f0d5cf`, 811 rulings, `[ap:BZ3HWQ]`):** end-to-end `oc.sh` `cards --open` **4.52 s** (8.69 s first run; Desk measured **2.7 s** in DR-20261207-133), `settled` **3.20 s** (~3–4 s is `scripts/oc.sh` venv startup; launcher fast-path `[ap:U7VE7Z]` declined at `[ap:4I5PKI]`); direct ext4 `python3` warm **0.41 s** (`cards --open`) / **0.49 s** (`settled`); in-process `oc_desk`: `cards --open` **0.125 s** warm / **0.481 s** +1-blob miss / **2.382 s** uncached; `settled` **0.161 s** warm / **2.071 s** uncached; `history --since 0` **0.171 s** warm / **2.197 s** uncached.
- **Leg 2 (`28a3a303`, 822 rulings, `[ap:3XQLMF]`):** in-process `cards --open` **0.098 s** warm / **0.259 s** +1-blob miss / **1.714 s** cold fill / **1.770 s** uncached; `settled --since 24h` **0.150 s** warm; full read (822) **0.130 s** warm / **2.045 s** uncached; end-to-end `oc.sh` `cards --open` **3.79 s** (v2 rebuild) / **4.39 s** (warm), `settled` **3.41 s**.

**What it leaves in place.** The patch is read-side relief only: rulings remain Markdown files in `nexus-data` Git on `/mnt/e` behind `writer.lock` (2 s poll, 900 s timeout, dropped on `Busy`); `desk-rulings.sqlite3` adds a fourth overlapping store in `~/.cache/` with `O(N)` miss/rebuild/fallback work; `cmd_rule` still blocks up to 900 s on skippable `ingest_level5`; `desk/runs/` (408+ folders) stays unpruned and scanned in full by `oc_desk.main` and `cmd_explain`; `index.sqlite3` still opens RW with `PRAGMA incremental_vacuum`; and all fifteen sibling full-scan/subprocess-per-record patterns above remain untouched.

## Where rulings meet Program Core, the engine store and the Docket today

Distinguishing what is built on `origin/main` from what exists only as unbuilt or uncleared design:

- **The engine's one SQLite store and Program Core as its reader (built).** `scripts/engine/store.py` (`Store.open`, `Store.write`) provides one durable SQLite database on the WSL ext4 disk (refuses `/mnt/`, WAL, `synchronous=FULL`, per-module table-prefix SQLite authorizer, `engine_schema`, `engine_once`, `engine_events`). Program Core (`Meta`, `docs/architecture/opc-program-core.md`, *"The database and observation path"*) runs inside `Keeper.run_pass` (nominal 5 s cadence, `meta_*` rebuildable tables + durable `meta_records`/`meta_retypes` + `engine_events`) and is strictly a **reader** of external feeds (OpenCode, Claude Catalog, Neon stored cards, NEXUS activity journal, Workflowy notes); `ProgramCards` is the one writer of local typed card sections. Program Core reads no Desk ruling store and holds no Desk ruling rows today.
- **Record kinds (`config/record_kinds.toml`, built).** `config/record_kinds.toml` (`list_version = 1`) defines 19 program record words plus `page` and `unknown`, including `decision` (*"A Conductor's decision or a Manager's or the Desk's ruling recorded in the program"*, tag `prog-decision`) and `steer` (*"A delivered message as recorded, including a follow-up or Ruling receipt"*, tag `prog-steer`). Production script creators stamp `record_kind` at Workflowy birth (`b8c3e2ad`, K6), and Program Core projects accepted births from the NEXUS activity journal into `meta_records` (`oc.sh meta kind`). Those kinds classify Workflowy Anchor Points inside programs, not the Desk's ruling files in `nexus-data`. The same file also lists four Docket entry kinds under `[entries.*]` (`question`, `notice`, `act`, `wait`), for which no store holds an entry yet (`docs/architecture/opc-program-core.md` lines 311–312).
- **The Desk's run and offer path through the engine (built, `17706605` / P3 E3.1).** `scripts/engine/seats/batch.py:offer_to_desk` decides offered items, commits an `offering` claim with a UUID token into `seats_batches` in the engine SQLite store, and spawns a detached transient child (`oc-desk-offer-<token>`) running `oc.sh desk run` (`scripts/oc_desk.py:cmd_run`) so the keeper's pass never waits on Desk startup. `cmd_run` writes `desk/runs/DK-…/run.json` (carrying `offer` for offered runs, `null` for hand-started runs), executes CAS `offering(T) → claimed(T)` before starting the Desk seat, and promotes `claimed(T) → accepted(T)` on launch (or `released(T)` on failure); `batch.reconcile_offers` settles accepted items to state `desk` in `seats_items`. `batch.confirm_offer` (`scripts/engine/seats/batch.py:1005–1032`) is the one shared linearization point on `seats_batches(role, batch)` enforced by `cmd_rule` and `cmd_finish` (and contracted — not yet built — for S10.2 `gitwriter.drain`). Once launched, no engine table tracks the Desk's rulings or open cards: `seats_items` prunes settled `desk` items after 7 days regardless of ruling state (`docs/architecture/opc-desk-delivery.md` lines 315, 329–331).
- **T10QLX's Docket (designed, unbuilt, not cleared by its Tower).** Reviewed design `[ap:3ULS14]` rev 2 proposes `docket_*` tables inside the engine's one SQLite store (`docket_decisions` rows `D-NNNN`, graph edges, independent facts, computed next-act owner, keeper recurring check, engine-owned delivery via `Door`, `desk rule` recording a revision on the row). On `main`, only read/card seams exist with zero production callers (`engine/meta/rules.py:rebuild_reading`, `milestone_verdict`; `ProgramCards.typed_wait`, `milestone`; `[entries.*]` in `record_kinds.toml`). No `docket_*` table, CLI, or keeper step is built. Its Tower flight `[ap:0CNNI8]` ruled **not cleared** with ten open blocking questions **R1–R10** (including R3: one writer per fact, *"Program Core must remain a reader and ProgramCards its existing writer"*, and R6: operational ruling authority precedence), and Dan approved Opus RECON `[ap:53CJ6I]` recommendations 1–5 (`[ap:3X5TLR]`) for its next design pass. Its own current-state table (`[ap:3ULS14]` line 68; `opc-desk-delivery.md` line 317 on unmerged branch `t10qlx/leg9-ground-truth`, head `1019ce2e`, pin `95a5d8ae`, not merged or Tower-cleared) places rulings in `nexus-data` Git, and its human account `[ap:ZB60KZ]` never names Desk rulings.
- **Locked destination legs S10 and M1 (locked spec `[ap:4DPUFC]` rev 2.8, `[ap:LV2G12]` rev 3.2 §2; not yet built into `oc_desk.py`).**
  - **S10 · nexus-data's write path** (`[ap:4DPUFC]` §11c, assigned to Destination build `[ap:2250HK]`): keeps rulings in `nexus-data` Git, splits `run.lock` from `writer.lock` (S10.1), adds foreground turn + ext4 durable request queue `requests/active/` + `confirm_offer` in `gitwriter.drain` + removes `oc_desk.main`'s run scan (S10.2), narrows reads and adds a Git-committed `memory/rulings/open-cards.json` kept list (S10.3), detaches `cmd_rule`'s level-5 ingest child (S10.4), relocates the writable `nexus-data` copy to Linux ext4 `~/nexus-data` with E: as a read-only fast-forwarded view (S10.5), and adds size/commit-time/churn alarms (S10.6).
  - **M1 · Manager memory's index** (`[ap:4DPUFC]` §11b, assigned to Manager memory `b196a429` quick program): compacts `index.sqlite3` (4-bit vectors, external-content FTS5, incremental reclaim), applies Dan's retention windows (**L5 rulings and grill notes = 180 days**, L1/L4/L6 kept, L2 1 year, L3 90 days; 30 GB line), introduces read-only `store.open_reader(cfg)` so readers never write or reclaim, moves `vectors/` publication to writers under `ingest.lock`, enforces `ingest.lock` before `open_index`, and trims `~/.local/state/opencode-companion/memory/` (`ingest.log` 14 days; finished synced `desk/runs/` packed monthly after 30 days).

## The curated slice (`opc-desk-rulings`)

Twenty-eight entry points carry `opc-desk-rulings` (kept alongside `opc-memory` / `opc-export` / `opc-pane`
where already present).

| File | Symbols |
|---|---|
| `scripts/oc_desk.py` | `allocate`, `cmd_run`, `cmd_rule`, `_read_rulings_cached`, `read_rulings`, `sync_receipts`, `cmd_finish`, `cmd_cards`, `cmd_settled`, `cmd_history`, `_report_view`, `_ExplainCard`, `cmd_explain`, `cmd_fate`, `proxy_context`, `main` |
| `scripts/memory/formats.py` | `render_ruling`, `parse_ruling_file` |
| `scripts/memory/l45_files.py` | `ruling_document`, `ingest_rulings` |
| `scripts/memory/gitwriter.py` | `MemoryWriter` |
| `scripts/memory/store.py` | `Index.commit`, `open_index` |
| `scripts/memory/claims.py` | `read_topics`, `cmd_claim_add` |
| `scripts/oc_mem.py` | `status_data`, `main` |
| `transcription-pane/desk_history.py` | `DeskHistory` |

---

## Proposed: after the redesign (not built)

*Proposed Architecture delta for `[ap:GF1M66]` Leg 3 (rev 9, amended for Tower landing flight 2 `[ap:IFHJ6T]` R3.A–R3.B on the S10 import partition; candidate `desk_*` slice of `[ap:TE5SN4]`'s one shared database schema and one API; design only — nothing below is built or activated yet). Full specification and lifecycle checks live in `[ap:3TBSI8]` rev 9.*

**What disappears before anything is added (deletion test first):**
- **Stores collapsed from 4 to 1 authority + 1 derived cache:** Store 3 (`desk-rulings.sqlite3`, `[ap:75PI5Q]` stopgap) is deleted; Store 1 (`nexus-data/memory/rulings/` incl. S10.3 `open-cards.json` + `memory/desk-modes.yaml`) is retired as an operational store — after pausing `oc-engine.service`, `oc-export.timer`, and `oc-mem-{ingest,claims}.timer` (draining running `oc-export.service` + `oc-mem-{ingest,claims}.service` to `inactive`), draining all active Desk/proxy seats, `oc-desk-{offer,explain,ingest,deliver}-*` units, and S10 `pending`/`delivered` requests on old code, publishing fail-closed `cutover_state`, completing the verified pre-flip transition of the entire permitted `manager`/operator cohort, and holding `writer.lock` + `run.lock` + `ingest.lock` + `state_dir/requests/requests.lock`, `import-legacy` migrates remaining S10 Desk requests out of `requests/active/` into `desk_deliveries` by exact route & receipt (`committed` with null `claim`/`dispatched`/`receipt` or proved pre-dispatch direct-steer dead-claim → `pending`, `legacy_imported=0`; unbound dead-claim old `standing_role` or any `uncertain` [bound or unbound] → `uncertain`, `legacy_imported=1` in `desk_deliveries_legacy_open`; outer `delivered` mapped strictly by `delivery.receipt.state`: `delivered`/`queued`/`logged` preserved distinctly, definite unsent `failed` → retryable `failed`/`legacy_imported=0` or `superseded`, missing/inconsistent receipt → `uncertain`/`legacy_imported=1`), moves legacy Git files atomically to `memory/archive/{rulings-pre-db/,desk-modes-pre-db.yaml}` (preserving 100% of Git history and fencing update writers), and flips `cutover_state='live'`; Store 2's operational files (`run.json`, `cards.json`, `counters.json` + lock) move into `desk_*` tables (run folders keep optional raw debug scratch only, never scanned by Desk commands).
- **Removed paths & retired S10 Desk sidecars (revalidated at `9a2d1cea` / `276278d2`):** `oc_desk.py` drops `read_rulings`, `_read_rulings_cached` (+ 5 helpers), `ruling_files`, `sync_receipts`, `main()`'s run-folder scan, `cmd_explain`'s run-folder scan + per-item `Repo.show`, `allocate()`'s 9P glob/lock, synchronous `ingest_level5`, regex `send_state`, and all `MemoryWriter` / `writer.lock` calls. The S10.3 `open-cards.json` sidecar, S10.2 Desk-only request kinds/delivery handlers (`oc-desk-deliver-*`, `migrate_unsynced_runs_once`), Desk-writing `seed` subpaths (`gitwriter._apply_seed` `part == "desk_modes"` / `"open_cards"`, and `part == "readme"`'s `bootstrap_open_cards_bytes` block at `gitwriter.py:868–870`), `memory/units.py:write_nexus_files`'s `seed:desk-modes` call (`units.py:216–230`), and `oc_export.cmd_run`'s Desk delivery/migration calls (`oc_export.py:1714, 1730, 1732`) are deleted/retired (retaining S10.1, S10.2 `requests/active/` + `oc-export.service` drain for non-Desk kinds `claim`/`horizon`/`seed(readme)`/`artifact`, S10.4 detached ingest reading `desk_*`, S10.5, S10.6).
- **Unchanged invariants:** `Store.write(module)` single-module-per-transaction isolation (`scripts/engine/store.py`, module `"desk"` added beside `engine`/`seats`/`meta`/`sb`, plus Store-owned `Store.read_snapshot()` using trusted `_run()` `BEGIN DEFERRED`/`COMMIT`/`ROLLBACK` and `_READ_ONLY` caller SQL); `batch.confirm_offer` monotonic offer latch transferred into `desk_runs.offer_accepted_at_ms` (driven within 60 s by `oc-desk-sweep.timer` with a `seats.prune_queue` retention guard until stamped); Program Core (`meta_*`) strictly read-only; `ProgramCards` sole local card writer; no blind resend or post-supersession send across both delivery routes (`direct_steer`: `oc_steer` + already-landed `e8d901a6` `dispatch_hook` post-compose `message_sha256` + `attempt_seq` fencing + `may_resume` R10 + `Door.look`; `standing_role` for `role:allocator`: 4-file additive guard chain `Seats.deliver(..., guard=...)` → `address.deliver(..., guard=...)` → `Door.send(..., guard=...)` → `Act.intend(..., guard=...)` linearizing the first `engine_once` intent against `Desk.set_fate` via SQLite `BEGIN IMMEDIATE`, with `OnceCancelled` preventing late sends and `Door.receipt` reconciling accepted intents); closed 3-kind delivery vocabulary (`ruling_to_program`, `ruling_to_manager`, `card_notice` covering both open `to-dan` cards and `show_dan` decisions); immutable `desk_seq_log(seq, chain_hash)` witness for L5 incremental vs restore reconciliation; zero Desk I/O on the 5 s `Keeper.run_pass` or read-only `oc-engine-check.timer`.

### Proposed store architecture (1 authority + 1 derived search cache)

```mermaid
flowchart TB
    subgraph WRITERS["Desk writers (zero nexus-data writer.lock, zero run-folder scans)"]
        RUN["oc_desk.cmd_run<br/>CAS offer claim -> desk_runs + desk_run_items + desk_counters"]
        RULE["oc_desk.cmd_rule<br/>existing-ruling retry check first -> open_reader quote check -> confirm_offer latch -> atomic desk tx -> DeliverySeam -> detached L5 kick"]
        FIN["oc_desk.cmd_finish<br/>confirm_offer -> indexed run check -> card_notice DeliverySeam -> enroll explain"]
        FATE["oc_desk.cmd_fate (close/confirm/overrule/wipe)<br/>atomic desk_rulings + desk_ruling_fates (R6 actor/rev) +<br/>answered/overruled/wiped supersede unsent deliveries &amp; empty card_notice + desk_seq_log"]
        EXP["oc_desk.cmd_explain + _ExplainCard<br/>indexed desk_runs_explain_pending -> report_* update + desk_seq_log"]
        MODE["oc_desk.cmd_mode<br/>desk_modes primary-key write"]
        SWEEP["oc-desk-sweep.timer (1 min, watched by oc-engine-check JOBS)<br/>fast indexed scan only -> offer-acceptance transfer + spawns detached units:<br/>oc-desk-deliver-&lt;key&gt; · oc-desk-explain · abandoned-run check"]
    end

    subgraph SHARED["Engine Room shared SQLite DB (WSL ext4, WAL, synchronous=FULL, Group A online backup)"]
        SEATS[("seats_* (module 'seats')<br/>seats_batches: batch.confirm_offer latch;<br/>seats.prune_queue retains accepted offer until desk_runs.offer_accepted_at_ms set")]
        subgraph DESKMOD["desk_* slice (module 'desk', scripts/engine/desk/)"]
            HOT[("Hot operational tables<br/>desk_rulings (PK ruling_id, partial UNIQUE live_item(run_id,item_ref),<br/>partial idx open_cards & settled, UNIQUE updated_seq,<br/>nullable FK decision_id -> future Docket)<br/>desk_seq_log (immutable PK seq -> chain_hash witness)<br/>desk_runs (offer_accepted_at_ms, partial idx pending_acceptance) · desk_run_items<br/>desk_deliveries (kind: ruling_to_program|ruling_to_manager|card_notice,<br/>route_kind: direct_steer|standing_role, door_key, attempt_seq, partial idx work & legacy_open)<br/>desk_modes · desk_counters (cutover_state) · desk_import_errors")]
            COLD[("Cold payload & audit tables (same DB, same tx)<br/>desk_ruling_bodies · desk_ruling_notes<br/>desk_ruling_evidence · desk_ruling_fates")]
        end
        META[("meta_* (Program Core: strictly read-only)<br/>docket_* (future T10QLX: reads desk_rulings via decision_id)")]
    end

    subgraph DERIVED["Derived search & vector cache (~/.cache/.../memory/, ext4)"]
        IDX[("index.sqlite3 (M1: 180d L5 window, read-only open_reader)<br/>docs(level=5, path='desk:DR-...'), chunks, fts_l5, vec, edges<br/>watermark: l5_desk_store_id + l5_desk_seq + l5_desk_chain_hash")]
    end

    subgraph FROZEN["Frozen pre-cutover history (archived under writer.lock + run.lock + ingest.lock + requests/requests.lock at cutover_state='live')"]
        GIT[("nexus-data/memory/archive/rulings-pre-db/<br/>837+ pre-cutover DR-*.md files (git mv preserves full history;<br/>fences update writers; drain + caller transition exclude create writers; zero new Desk commits)")]
    end

    subgraph READERS["Ruling readers (one shared Python API: engine.desk via Store.read_snapshot)"]
        CARDS["cmd_cards --open<br/>partial index desk_rulings_open_cards: O(k_open + log N)"]
        SETTLED["cmd_settled --since<br/>partial index desk_rulings_settled: O(k_window + log N)"]
        HIST["cmd_history --since | --id + App DeskHistory<br/>written_at_ms / PK lookup: O(k_window + log N)"]
        L5ING["l45_files.ingest_rulings (15 min timer + detached kick)<br/>Store.read_snapshot() verifies desk_seq_log[l5_seq].chain_hash:<br/>incremental O(k_changed + log N) · 180d keyset+eligibility rebuild O(k_180d + log N)"]
        MEM["oc.sh mem search / show / walk<br/>M1 store.open_reader(cfg)"]
    end

    SEAM[["DeliverySeam (single cutover swap point for TE5SN4 messages_as_rows / broker / T10QLX Door)<br/>direct_steer: oc_steer + dispatch_hook message_sha256 (landed e8d901a6) + may_resume R10 + Door.look<br/>standing_role (role:allocator): Seats.deliver -> address.deliver -> Door.send -> Act.intend(guard) BEGIN IMMEDIATE fence"]]

    RUN -->|"1. seats tx: claim/accept"| SEATS
    RUN -->|"2. desk tx"| HOT
    RULE -->|"1. seats tx: confirm_offer latch"| SEATS
    RULE -->|"2. one atomic desk tx"| HOT
    RULE -->|"same desk tx"| COLD
    RULE -->|"read-only quote check"| IDX
    RULE -->|"3. bound-target delivery"| SEAM
    SEAM -->|"receipt + desk_seq_log"| HOT
    RULE -.->|"4. detached non-blocking kick"| L5ING
    FIN -->|"confirm_offer"| SEATS
    FIN --> HOT
    FIN -->|"card_notice"| SEAM
    FATE --> HOT
    FATE --> COLD
    EXP --> HOT
    MODE --> HOT
    SWEEP -->|"reconcile / spawn detached"| SEAM
    SWEEP -.->|"partial index read + offer transfer"| HOT
    SWEEP -.->|"read-only seats_batches check"| SEATS

    CARDS -.->|"Store.reader()"| HOT
    SETTLED -.->|"Store.reader()"| HOT
    HIST -.->|"Store.reader()"| HOT
    HIST -.->|"cold join"| COLD
    L5ING -.->|"Store.reader() desk_seq_log + updated_seq"| HOT
    L5ING -.->|"structured notes & evidence"| COLD
    L5ING -->|"under ingest.lock"| IDX
    MEM -.->|"open_reader (RO)"| IDX
    GIT -.->|"one-time idempotent C2 import under writer.lock"| HOT
    META -.->|"future Docket reads"| HOT
```

### Proposed write and read sequence (after redesign, not built)

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller (Desk seat, Manager, App)
    participant D as oc_desk.py
    participant API as engine.desk (Store / WAL ext4)
    participant S as seats_batches (confirm_offer)
    participant DEL as DeliverySeam (oc_steer / Door)
    participant I as index.sqlite3 (L5 derived)

    Note over C,I: Write path (desk rule) — zero writer.lock, zero 9P glob, zero sync L5 wait
    C->>D: oc.sh desk rule --run DK-... --file draft.yaml
    D->>I: store.open_reader(cfg) (read-only quote evaluation; no write lock)
    D->>S: batch.confirm_offer(store, offer) if offer_accepted_at_ms IS NULL (irreversible CLAIMED -> ACCEPTED latch)
    D->>API: BEGIN IMMEDIATE (module 'desk', <5 ms on ext4):<br/>check desk_run_items.ruling_id first (idempotent retry before active-run gate);<br/>on new issue: verify active run & offer_accepted_at_ms, bump desk_counters,<br/>INSERT desk_rulings + bodies/notes/evidence + desk_deliveries + desk_seq_log(seq, chain_hash),<br/>UPDATE desk_run_items.ruling_id -> COMMIT
    opt outcome delivers (TO_PROGRAM or to-manager)
        D->>API: claim desk_deliveries row (state IN pending/failed, legacy_imported=0, per-kind valid:<br/>ruling_to_program active/confirmed · ruling_to_manager active · card_notice finished & open to-dan OR active/confirmed show_dan)
        D->>DEL: direct_steer: on_dispatch persists (session,backend,mid,sha256) WHERE attempt_seq=? AND valid;<br/>standing_role (role:allocator): Seats.deliver -> address.deliver -> Door.send -> Act.intend checks _READ_ONLY guard + INSERT engine_once in one BEGIN IMMEDIATE (OnceCancelled if fate won)
        DEL-->>D: structured outcome (delivered | logged | failed | uncertain | OnceCancelled; may_resume R10 on direct_steer; Door.receipt on standing_role)
        D->>API: UPDATE desk_deliveries (direct_steer: WHERE attempt_seq=?; standing_role: record_standing_receipt for committed engine_once) + desk_rulings.delivery_state + desk_seq_log -> COMMIT
    end
    D--)I: spawn detached oc-desk-ingest-<id> (non-blocking; 15-min timer backstop pulls updated_seq > l5_desk_seq)

    Note over C,I: Read paths — O(k + log N) forever, single WAL snapshot (Store.read_snapshot)
    C->>D: oc.sh desk cards --open
    D->>API: Store.read_snapshot() (trusted BEGIN DEFERRED, _READ_ONLY SQL):<br/>partial index desk_rulings_open_cards + bodies/notes join -> COMMIT
    C->>D: oc.sh desk settled --since 24h
    D->>API: Store.read_snapshot(): partial index desk_rulings_settled (written_at_ms >= cutoff) -> COMMIT
    C->>D: oc.sh mem ingest --levels 5
    I->>API: Store.read_snapshot(): verify (store_id, desk_seq_log[l5_seq].chain_hash) -> SELECT WHERE updated_seq > l5_desk_seq ORDER BY updated_seq LIMIT B
```
