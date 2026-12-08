# Manager memory: its stores, their writers, and the index's read entry

**Beacon tags:** `opc-memory` (this page), with `opc-memory-time` for event dates and current reads
([diagram](opc-memory-time.md)), `opc-export` for the writer lock the memory shares ([diagram](opc-export.md)), and
the Desk's own paths ([diagram](opc-desk.md)).
**Drawn from:** `main` after P4 S10 (S10.1–S10.6 landed, before M1; live move via `oc.sh export relocate --apply`).
This is the architecture as it is, faults included; it draws no planned fix.
**Scope:** where the memory keeps what it writes, who writes each store and under which lock, what the index's read
entry does when it opens, and which reads or stores still grow with history. How search ranks and dates:
`docs/memory.md` and `opc-memory-time.md`.

## The stores and their writers

```mermaid
flowchart TB
    subgraph NX["nexus-data/memory/ (Git; ~/nexus-data on ext4 after live relocate)"]
        RUL["rulings/YYYY/MM/DD/DR-*.md + open-cards.json<br/>level 5, one file per ruling + kept open-card list"]
        CLM["claims topic files, horizon.md<br/>level 4"]
        MOD["desk-modes.yaml, README.md"]
    end
    WL[("writer.lock + waiting mark<br/>Repo.foreground() blocking turn")]
    subgraph ST["~/.local/state/opencode-companion/memory/"]
        REQ["requests/active/‹seq›-‹id›.json (→ requests/done/),<br/>serialized by requests.lock"]
        CNT["counters.json and its flock<br/>Desk-NNN and DR ids"]
        RUNS["desk/runs/DK-*/<br/>run.lock, batch.json, run.json, cards.json,<br/>conversation.md, drafts/, rounds/"]
        ILK["ingest.lock"]
        LOG["ingest.log<br/>one JSON line per ingest or embed"]
        CR["claims/run.lock and claim runs"]
    end
    subgraph CA["~/.cache/opencode-companion/memory/"]
        IDX[("index.sqlite3, WAL<br/>docs, chunks, FTS5, vec, edges")]
        VEC["vectors/*.npy<br/>one matrix per level and space"]
        RCH[("desk-rulings.sqlite3, WAL<br/>HEAD:memory/rulings blob cache")]
    end
    MW["MemoryWriter.submit: a request first,<br/>then the foreground turn"]
    DESK["oc.sh desk rule, fate, finish,<br/>explain, mode"]
    CLW["claim writer: mem claim add,<br/>claims horizon"]
    SEED["units.write_nexus_files"]
    HTML["oc.sh html land (artifact + lead.json)"]
    ING["oc.sh mem ingest<br/>timer every 15 min, at :13 :28 :43 :58"]
    EMB["mem embed, and ingest's embed step"]
    CMP["mem compact, an explicit conversion"]
    SRCH["mem search, show, walk,<br/>the Desk's quotation check"]
    DESK --> MW
    CLW --> MW
    SEED --> MW
    HTML --> MW
    MW --> REQ
    MW -->|"blocking flock + waiting mark"| WL
    WL -->|"gitwriter.drain"| RUL
    WL -->|"gitwriter.drain"| CLM
    WL -->|"gitwriter.drain"| MOD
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
| `nexus-data/memory/` (rulings, `open-cards.json`, claims, horizon, modes, README) | `gitwriter.drain` (invoked by `MemoryWriter.complete` and `oc_export` runs) for `oc_desk`, `claims`, `units`, and `oc_html` | `Repo.foreground()` blocking `writer.lock` with waiting mark (or export `Repo.bulk()`) | none: Git keeps every version |
| `requests/active/` and `requests/done/` | `MemoryWriter.submit`, `gitwriter.drain`, `claim_delivery`, `record_dispatched`, `reconcile_delivery`, `resolve_delivery`, `advance_active` | `requests.lock` (never spans Git I/O or steer sends; strict order `run.lock → writer.lock → requests.lock`) | `done` pruned after 24 h; `failed` pruned after 7 days; `uncertain` retained in `active/` until reconciled or explicitly resolved |
| `index.sqlite3` | `cmd_ingest` (all six levels, then embed), `mem embed`, `vectors.maintain`, `compact.run`; and every reader's open (below) | `ingest.lock` for ingest only (non-blocking: a second ingest skips); SQLite's own write lock, `timeout=10` s, for everyone | deletes only for corrections; nothing leaves by age |
| `vectors/*.npy` | whichever process first scores a level whose cached matrix no longer matches: `search.search` (through `vectors.source`), or `vectors.maintain` (an explicit rebuild of all six) | none: temporary files, then `os.replace` | rebuilt whole on each generation change |
| `desk-rulings.sqlite3` | `oc_desk.read_rulings` on `HEAD:memory/rulings` tree changes | SQLite WAL, `timeout=2` s (read-only WAL snapshot on warm hit; `BEGIN IMMEDIATE` tree-pinned reconciliation on miss; falls back to uncached batch read) | rebuildable cache synced incrementally by pinned tree and blob SHA; deleted rulings are removed atomically on sync |
| `ingest.log` | `cmd_ingest`, `mem embed` (`append_log`) | none | none: one line per run, appended forever |
| `desk/runs/DK-*/` | `oc_desk.cmd_run`, `cmd_rule`, `cmd_finish`, `gitwriter` projections, the Desk seat itself | `<run_dir>/run.lock` serializes `run.json` + `cards.json` mutations (`counters.json` has its own `flock` for ids) | none: one folder per Desk run, kept forever |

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

`oc_desk.cmd_rule` persists its `rule` request in `requests/active/` before waiting, acquires `writer.lock` via
`Repo.foreground()` (at most one export apply ahead), drains and commits the ruling + `open-cards.json` update,
delivers the ruling (recording bound target + `message_id` + `message_sha256` on dispatch), projects `run.json` under
`<run_dir>/run.lock`, and launches `ingest_level5` as a **detached** child (`oc-desk-ingest-<token>` transient user
unit via `systemd-run --user`, falling back to a detached `subprocess.Popen`) without waiting for it. `cmd_rule`
returns immediately with `level5_ingest: {"started": true, ...}` (or `{"started": false, "error": ...}` if spawning
fails); the ruling is already committed in Git, and the 15-minute `oc-mem-ingest.timer` remains the safety net if the
detached ingest skips behind an active ingest lock.

## Timers

- `oc-mem-ingest.timer`: every 15 minutes at :13, :28, :43, :58 (`TimeoutStartSec=840`, idle I/O). Levels 1 to 6,
  App notes, then immediate L1 and L2 vectors and hourly L3 to L6 vectors.
- `oc-mem-claims.timer`: daily at 12:30 UTC, `mem claims run --no-wait` under `claims/run.lock`; its seat writes claims
  through `MemoryWriter.submit` + `complete`.

## Where it is fragile today

- **The read entry is still a writer's entry (until M1).** `open_index` opens read-write and commits; on a converted
  file every open reclaims pages. A search or a Desk quotation check can wait up to 10 s behind an ingest and then
  fail.
- **A search can still rebuild `vectors/` (until M1).** One global `vec_generation` is bumped by `store.upsert_doc`
  when it replaces an existing document, by `embed.save_vectors` when it saves at least one vector, and by `compact`
  in the new file. The next search then rebuilds each level it scores before it answers: read-only to SQLite, a write
  to the filesystem, and a read that grows with the level.
- **Run folders and `ingest.log` still grow (until M1's trim).** `oc_desk.main` no longer scans run folders before
  writes, so historical folders no longer slow Desk commands, but they are not yet packed or trimmed by age.
- **The live Git working copy stays on E: behind 9P until the Manager runs `oc.sh export relocate --to ~/nexus-data --apply`.**
  S10.5 is landed on `main` (with `gitwriter.recover` / `git-intent.json` deleted); commits move onto Linux ext4 once
  that one quiet-moment move completes.

Code: `scripts/memory/gitwriter.py` (`MemoryWriter`, `drain`, `claim_delivery`, `record_dispatched`,
`reconcile_delivery`, `resolve_delivery`, `advance_active`, `migrate_unsynced_runs_once`),
`scripts/memory/l45_files.py` (`OPEN_CARDS_PATH`, `parse_open_cards`, `update_open_cards_bytes`,
`bootstrap_open_cards_bytes`, `bootstrap_open_cards`), `scripts/memory/store.py` (`open_index`, `Index.commit`,
`upsert_doc`), `scripts/memory/vectors.py` (`source`, `level_matrix`, `build_matrix`, `maintain`), `scripts/oc_mem.py`
(`main`, `cmd_ingest`, `append_log`), `scripts/oc_desk.py` (`cmd_rule`, `ingest_level5`), `scripts/memory/claims.py`,
`scripts/memory/units.py`, units `scripts/systemd/oc-mem-{ingest,claims}.{timer,service}`.
