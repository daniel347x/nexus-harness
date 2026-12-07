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
