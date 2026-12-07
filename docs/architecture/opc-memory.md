# Manager memory: its stores, their writers, and the index's read entry

**Beacon tags:** `opc-memory` (this page), with `opc-memory-time` for event dates and current reads
([diagram](opc-memory-time.md)), `opc-export` for the writer lock the memory shares ([diagram](opc-export.md)), and
the Desk's own paths ([diagram](opc-desk.md)).
**Drawn from:** `main` at `5d6ad841`. This is the architecture as it is, faults included; it draws no planned fix.
**Scope:** where the memory keeps what it writes, who writes each store and under which lock, what the index's read
entry does when it opens, and which reads grow with history. How search ranks and dates: `docs/memory.md` and
`opc-memory-time.md`.

## The stores and their writers

```mermaid
flowchart TB
    subgraph NX["nexus-data/memory/ (Git, Windows disk via 9P)"]
        RUL["rulings/YYYY/MM/DD/DR-*.md<br/>level 5, one file per ruling"]
        CLM["claims topic files, horizon.md<br/>level 4"]
        MOD["desk-modes.yaml, README.md"]
    end
    WL[("writer.lock<br/>the export's one flock")]
    subgraph ST["~/.local/state/opencode-companion/memory/"]
        INT["git-intent.json<br/>written only once writer.lock is held"]
        CNT["counters.json and its flock<br/>Desk-NNN and DR ids"]
        RUNS["desk/runs/DK-*/<br/>batch.json, run.json, cards.json,<br/>conversation.md, drafts/, rounds/"]
        ILK["ingest.lock"]
        LOG["ingest.log<br/>one JSON line per ingest or embed"]
        CR["claims/run.lock and claim runs"]
    end
    subgraph CA["~/.cache/opencode-companion/memory/"]
        IDX[("index.sqlite3, WAL<br/>docs, chunks, FTS5, vec, edges")]
        VEC["vectors/*.npy<br/>one matrix per level and space"]
        RCH[("desk-rulings.sqlite3, WAL<br/>HEAD:memory/rulings blob cache")]
    end
    MW["MemoryWriter.commit<br/>2 s polls up to 900 s"]
    DESK["oc.sh desk rule, fate, finish,<br/>explain, mode"]
    CLW["claim writer: mem claim add,<br/>claims horizon"]
    SEED["units.write_nexus_files"]
    ING["oc.sh mem ingest<br/>timer every 15 min, at :13 :28 :43 :58"]
    EMB["mem embed, and ingest's embed step"]
    CMP["mem compact, an explicit conversion"]
    SRCH["mem search, show, walk,<br/>the Desk's quotation check"]
    DESK --> MW
    CLW --> MW
    SEED --> MW
    MW -->|"flock"| WL
    MW --> INT
    MW --> RUL
    MW --> CLM
    MW --> MOD
    DESK --> RUNS
    DESK --> CNT
    ING -->|"non-blocking flock: held, skip"| ILK
    ING --> IDX
    ING --> LOG
    EMB --> IDX
    EMB --> LOG
    CMP --> IDX
    ING -.->|"reads one pinned commit, no lock"| NX
    SRCH -->|"open_index: read-write open"| IDX
    SRCH -->|"stale generation: rebuilds the matrix inline"| VEC
```

| Store | Writers | Lock | Retention today |
|---|---|---|---|
| `nexus-data/memory/` (rulings, claims, horizon, modes, README) | `MemoryWriter` only: `oc_desk` (`cmd_rule`, `cmd_fate`, `sync_receipts`, `_ExplainCard.persist`, `cmd_mode`), `claims` (`cmd_claim_add`, `_change_claim`, `cmd_claims_horizon`), `units.write_nexus_files` | the export's `writer.lock`, polled every 2 s up to 900 s | none: Git keeps every version |
| `index.sqlite3` | `cmd_ingest` (all six levels, then embed), `mem embed`, `vectors.maintain`, `compact.run`; and every reader's open (below) | `ingest.lock` for ingest only (non-blocking: a second ingest skips); SQLite's own write lock, `timeout=10` s, for everyone | deletes only for corrections; nothing leaves by age |
| `vectors/*.npy` | whichever process first scores a level whose cached matrix no longer matches: `search.search` (through `vectors.source`), or `vectors.maintain` (an explicit rebuild of all six) | none: temporary files, then `os.replace` | rebuilt whole on each generation change |
| `desk-rulings.sqlite3` | `oc_desk.read_rulings` on `HEAD:memory/rulings` tree changes | SQLite WAL, `timeout=2` s (read-only WAL snapshot on warm hit; `BEGIN IMMEDIATE` tree-pinned reconciliation on miss; falls back to uncached batch read) | rebuildable cache synced incrementally by pinned tree and blob SHA; deleted rulings are removed atomically on sync |
| `ingest.log` | `cmd_ingest`, `mem embed` (`append_log`) | none | none: one line per run, appended forever |
| `git-intent.json` | `MemoryWriter.commit`, cleared by `recover` | written under `writer.lock` | one file, removed after the commit |
| `desk/runs/DK-*/` | `oc_desk.cmd_run`, `cmd_rule`, `cmd_finish`, the Desk seat itself | none (`counters.json` has its own `flock` for ids) | none: one folder per Desk run, kept forever |

## The read entry: what opening the index does

Every entry opens the index through `memory.store.open_index`, the same opener the writers use. `oc_mem.main` opens
it before any command (search, show, walk and status included); `oc_desk.cmd_rule` opens it for the quotation check
(`desk_records.evaluate`), and so does `cmd_ask_proxy` for the proxy's context.

```mermaid
sequenceDiagram
    autonumber
    participant C as a reader, mem search or the Desk quotation check
    participant O as store.open_index
    participant I as index.sqlite3 in WAL
    participant W as a writer, the 15-minute ingest or embed
    C->>O: open_index(cfg)
    O->>I: sqlite3.connect, read-write, timeout 10 s
    O->>I: PRAGMA journal_mode=WAL, foreign_keys=ON
    O->>I: ALTER TABLE vec ADD COLUMN page_sha, only when it is missing
    O->>I: CREATE TABLE IF NOT EXISTS embedding_docs
    O->>I: commit, then on a converted file PRAGMA incremental_vacuum
    Note over O,I: a write on a converted file, auto_vacuum 2. The live index measured unconverted, auto_vacuum 0, reclaims nothing here
    W-->>I: holds SQLite's write lock while it ingests
    Note over C,W: a reader whose open must write waits up to 10 s, then 'index cannot be opened', exit 1
    C->>I: FTS and vector reads
    opt for each level the search scores, when its cached matrix does not match
        C->>I: stream every vector of that level, SELECT only
        C->>C: write that level's vectors/ matrix, ids and generation files
    end
```

## The Desk's ruling and the level-5 ingest

`oc_desk.cmd_rule` commits its ruling through `MemoryWriter`, delivers it, writes the run's `run.json`, and then runs
`ingest_level5`: `oc.sh mem ingest --levels 5 --no-embed` as a child it waits for, up to 900 s, before it returns.
That child opens the index first (`oc_mem.main` → `open_index`, above) and only then takes `ingest.lock`
non-blocking in `cmd_ingest`: when the 15-minute ingest holds it, the child prints "skipped" and exits 0, and the
ruling becomes searchable at the next timer ingest. On a converted file the open's `incremental_vacuum` needs
SQLite's write lock, so the child can instead fail at open (`index cannot be opened`, exit 1) after waiting up to
10 s. Observed 12-07 about 09:55Z: the live index is unconverted (`auto_vacuum` 0, `schema_version` 1), where no
statement of the open needs the write lock once WAL and `page_sha` are in place.

## Timers

- `oc-mem-ingest.timer`: every 15 minutes at :13, :28, :43, :58 (`TimeoutStartSec=840`, idle I/O). Levels 1 to 6,
  App notes, then immediate L1 and L2 vectors and hourly L3 to L6 vectors.
- `oc-mem-claims.timer`: daily at 12:30 UTC, `mem claims run --no-wait` under `claims/run.lock`; its seat writes claims
  through `MemoryWriter`.

## Where it is fragile today

- **Every write to `memory/` waits on the export's lock** with the 2 s poll and 900 s limit of [opc-export](opc-export.md),
  and persists nothing before the wait.
- **The read entry is a writer's entry.** `open_index` opens read-write and commits; on a converted file every open
  reclaims pages. A search or a Desk quotation check can wait up to 10 s behind an ingest and then fail.
- **A search can rebuild `vectors/`.** One global `vec_generation` is bumped by `store.upsert_doc` when it replaces an
  existing document, by `embed.save_vectors` when it saves at least one vector, and by `compact` in the new file (a
  `delete_doc` alone does not bump it). `vectors.load_matrix` also refuses a matrix whose index identity (path,
  device, inode), space, model, width, encoding or file stamps differ. The next search then rebuilds each level it
  scores, only those, before it answers: read-only to SQLite, a write to the filesystem, and a read that grows with
  the level.
- **The Desk waits for derived indexing.** `cmd_rule` returns only after its level-5 ingest child (up to 900 s), and
  that child is skipped silently while the timer's ingest runs.
- **Run folders and `ingest.log` only grow.** `oc_desk.main` reads every `desk/runs/DK-*/run.json` before each writing
  command ([diagram](opc-desk.md)).

Code: `scripts/memory/gitwriter.py` (`MemoryWriter`, `recover`), `scripts/memory/store.py` (`open_index`,
`Index.commit`, `upsert_doc`), `scripts/memory/vectors.py` (`source`, `level_matrix`, `build_matrix`, `maintain`),
`scripts/oc_mem.py` (`main`, `cmd_ingest`, `append_log`), `scripts/oc_desk.py` (`cmd_rule`, `ingest_level5`),
`scripts/memory/claims.py`, `scripts/memory/units.py`, units `scripts/systemd/oc-mem-{ingest,claims}.{timer,service}`.
