# Manager memory: its stores, their writers, and the index's read entry

**Beacon tags:** `opc-memory` (this page), with `opc-memory-time` for event dates and current reads
([diagram](opc-memory-time.md)), `opc-export` for the writer lock the memory shares ([diagram](opc-export.md)), and
the Desk's own paths ([diagram](opc-desk.md)).
**Drawn from:** D-3 on the additive D-1 foundation, then W6-Memory-Claims: durable claims in `claims.sqlite3`,
the derived `index.sqlite3` at schema v3, and the closed vocabulary in `config/memory_vocab.toml`.
**Not live:** D-4 Step 3 publishes D-2 and D-3 fail-closed; Step 5 flips `cutover_state = (1, 'live')`;
Step 6 runs the first DB-backed L5 ingest and resumes its timer. Activation (`[ap:KLD8GG]` §9(d)) runs the
one-time `oc.sh mem claims import-legacy` and the first v3 ingest; `open_reader` refuses a v2 index, so both
land before any read-only reader opens it.
**Scope:** where the memory keeps what it writes, who writes each store and under which lock, what the index's read
entry does when it opens, and which reads or stores still grow with history. How search ranks and dates:
`docs/memory.md` and `opc-memory-time.md`.

## The stores and their writers

```mermaid
flowchart TB
    subgraph NX["nexus-data/memory/ (Git; ~/nexus-data on ext4 after live relocate)"]
        RUL["rulings/YYYY/MM/DD/DR-*.md + open-cards.json<br/>level 5, one file per ruling + kept open-card list<br/>pre-cutover rulings; D-3 L5 reads the Desk store, not these files"]
        CLM["claims/*.md + horizon.md<br/>level 4, strictly one-way S10 rendered views of claims.sqlite3<br/>no ingest reads them"]
        MOD["desk-modes.yaml, README.md"]
    end
    WL[("writer.lock + waiting mark<br/>Repo.foreground() blocking turn")]
    subgraph ST["~/.local/state/opencode-companion/memory/"]
        REQ["requests/active/‹seq›-‹id›.json (→ requests/done/),<br/>serialized by requests.lock"]
        CNT["counters.json and its flock<br/>Desk-NNN and DR ids"]
        RUNS["desk/runs/DK-*/<br/>run.lock, batch.json, run.json, cards.json,<br/>conversation.md, drafts/, rounds/"]
        ILK["ingest.lock"]
        LOG["ingest.log<br/>one JSON line per ingest or embed"]
        CR["claims/run.lock (claim runs live in claims.sqlite3)"]
        CDB[("claims.sqlite3 (0600, WAL, FULL)<br/>9 tables: sole L4 claims & CW runs authority<br/>backup Group P")]
    end
    subgraph CA["~/.cache/opencode-companion/memory/"]
        IDX[("index.sqlite3, WAL, schema v3<br/>index_manifest · ingest_watermarks · source_watermarks<br/>docs/chunks/FTS5/vec/edges with split export_state/adjudication_state<br/>integer composite canonical FK, zero meta KV<br/>L5 rows at desk:DR-*, l5_desk watermark")]
        VEC["vectors/*.npy<br/>one matrix per level and space"]
        RCH[("desk-rulings.sqlite3, WAL<br/>HEAD:memory/rulings blob cache<br/>not an L5 ingest source after D-3")]
    end
    MW["MemoryWriter.submit: a request first,<br/>then the foreground turn"]
    DESK["oc.sh desk rule, fate, finish,<br/>explain, mode"]
    CLW["claim writer: mem claim add,<br/>claims horizon"]
    SEED["units.write_nexus_files"]
    HTML["oc.sh html land (artifact + lead.json)"]
    ING["oc.sh mem ingest<br/>timer every 15 min, at :13 :28 :43 :58<br/>L4: ClaimsStore.changed_since; L5: Desk.reader (D-3); pre-flip exit 75"]
    EMB["mem embed, and ingest's embed step"]
    CMP["mem compact, an explicit conversion"]
    SRCH["mem search, show, walk,<br/>the Desk's quotation check<br/>open_index today; open_reader for D-2"]
    D3[("engine store desk_* tables<br/>D-3's sole L5 source, inert pre-flip")]
    DESK --> MW
    CLW -->|"SQLite-first claim and run writes"| CDB
    CLW -->|"one-way S10 render"| MW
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
    ING -.->|"today: one pinned commit, no lock"| NX
    ING -.->|"ClaimsStore.changed_since"| CDB
    ING -.->|"D-3: read-only snapshot pages"| D3
    SRCH -->|"open_index: read-write open<br/>open_reader: strict v3, IndexMigrationRequired on v2"| IDX
    SRCH -->|"stale generation: rebuilds the matrix inline"| VEC
```

| Store | Writers | Lock | Retention today |
|---|---|---|---|
| `nexus-data/memory/` (rulings, `open-cards.json`, claims, horizon, modes, README) | `gitwriter.drain` (invoked by `MemoryWriter.complete` and `oc_export` runs) for `oc_desk`, `claims`, `units`, and `oc_html` | `Repo.foreground()` blocking `writer.lock` with waiting mark (or export `Repo.bulk()`) | none: Git keeps every version; L5 rulings here are pre-cutover history once D-4 flips, and D-3's L5 ingest reads `desk_*` instead; `claims/*.md` and `horizon.md` are strictly one-way S10 rendered views of `claims.sqlite3`, which no ingest reads |
| `claims.sqlite3` (`~/.local/state/opencode-companion/memory/`, `0600`, WAL, `synchronous=FULL`, `foreign_keys=ON`) | `ClaimsStore` — the claim writer (`oc-mem-claims.timer`), `oc_desk`/`gitwriter` S10 renders and the one-time `oc.sh mem claims import-legacy`; `l45_files.ingest_claims` only reads it | `claims/run.lock` for claim runs; SQLite's own lock, `timeout=15` s, for everyone | none: durable authority, copied as SQLite Group `P` (`6h:4, daily:14, weekly:4`); the 9-table schema persists a topic's `slug`/`title`/`updated_at_ms` and a quote's `claim_id`/`ord`/`ref`/`quote_text` only — never a topic header or per-quote metadata |
| `requests/active/` and `requests/done/` | `MemoryWriter.submit`, `gitwriter.drain`, `claim_delivery`, `record_dispatched`, `reconcile_delivery`, `resolve_delivery`, `advance_active` | `requests.lock` (never spans Git I/O or steer sends; strict order `run.lock → writer.lock → requests.lock`) | `done` pruned after 24 h; `failed` pruned after 7 days; `uncertain` retained in `active/` until reconciled or explicitly resolved |
| `index.sqlite3` (schema v3, atomic `migrate_v2_to_v3` from v2) | `cmd_ingest` (all six levels, then embed; L4 is `l45_files.ingest_claims` from `ClaimsStore.changed_since`, L5 is D-3's `l45_files.ingest_rulings`, dormant pre-flip), `mem embed`, `vectors.maintain`, `compact.run`; and every reader's open (below; `open_reader`: strict v3, `IndexMigrationRequired` on v2) | `ingest.lock` for ingest only (non-blocking: a second ingest skips); SQLite's own write lock, `timeout=10` s, for everyone | `retention.prune` deletes whole aged L2 (730 d), L3 (180 d) and L5 (730 d) documents; corrections delete single documents |
| `vectors/*.npy` | whichever process first scores a level whose cached matrix no longer matches: `search.search` (through `vectors.source`), or `vectors.maintain` (an explicit rebuild of all six) | none: temporary files, then `os.replace` | rebuilt whole on each generation change |
| `desk-rulings.sqlite3` | `oc_desk.read_rulings` on `HEAD:memory/rulings` tree changes | SQLite WAL, `timeout=2` s (read-only WAL snapshot on warm hit; `BEGIN IMMEDIATE` tree-pinned reconciliation on miss; falls back to uncached batch read) | rebuildable cache synced incrementally by pinned tree and blob SHA; deleted rulings are removed atomically on sync. D-3's L5 ingest never reads it and never falls back to it |
| `ingest.log` | `cmd_ingest`, `mem embed` (`append_log`) | none | none: one line per run, appended forever |
| `desk/runs/DK-*/` | `oc_desk.cmd_run`, `cmd_rule`, `cmd_finish`, `gitwriter` projections, the Desk seat itself | `<run_dir>/run.lock` serializes `run.json` + `cards.json` mutations (`counters.json` has its own `flock` for ids) | today none. Once the Desk is live, D-3's `retention.trim_desk_runs` removes terminal runs older than 30 days (default), reading `desk_runs.state` only: `starting`, `running`, recent and unknown folders stay, and `run.json`/`receipts_synced` are never read |

The stored `meta_records` kind is projected onto the Desk's retrieval categories by `scripts/memory/labels.py:kind_of_title`
through `scripts/record_kinds.py:retrieval_kind_of` (`config/record_kinds.toml`); the `socket -> result` mapping is
strictly retrieval semantics — never completion, landing proof or a `## Result` receipt.

## Level 4 from ClaimsStore & Index v3

`config/memory_vocab.toml` is the closed vocabulary (`memory.vocab.load_vocab`): the seven document-key
prefixes, the five `adjudication_states`, the claim kinds, scopes, states and run states, the chunk
classes, the edge kinds and the eight `ingest_scopes`. `claims.sqlite3` is the sole durable authority for
L4 claims and claim-writer runs: `mem_claims_meta`, `mem_claim_topics`, `mem_claims`, `mem_claim_quotes`,
`mem_claim_programs`, `mem_claim_supersedes`, `mem_claim_runs`, `mem_claim_run_days` and
`mem_s10_applied_requests`, created by `ClaimsStore` at `0600` with WAL, `synchronous=FULL` and
`foreign_keys=ON`. `oc.sh mem claims import-legacy` is the one-time importer of committed
`memory/claims/*.md` and legacy `run.json` through the sole permitted `formats.parse_topic_file` caller;
`gitwriter` renders `topic_payload`/`build_digest` (`DigestBundle`) from SQLite only, strictly one-way (S10).

`l45_files.ingest_claims(args, cfg, *, claims=None, repo=None)` reads the authority through
`ClaimsStore.changed_since(store_id, cursor_int, full=...)` and records the returned identity and sequence
in `ingest_watermarks('l4_claims')` (`store_id`, `cursor_int`, `last_counts_json`) — a caught-up run
performs no index write; a store identity change, a rewind or `--full` reconciles every claim and prunes
level-4 documents the authority no longer holds. `repo` is accepted and ignored. The derived document keeps
the `claim:<CLM>` key with one chunk for the claim and one for its quotations, re-verifying each quotation
against its named L1 turn.

`index.sqlite3` is schema v3: `PRAGMA user_version == 3`, `index_manifest`, `ingest_watermarks` and
`source_watermarks` replace the v2 `meta` KV table, documents split the old display state into
`export_state` (levels 3 and 6) and `adjudication_state` (levels 4 and 5), and chunk canonical links are an
integer `(canonical_doc_id, canonical_chunk_index)` composite foreign key. A v2 file migrates once,
atomically, through `store.migrate_v2_to_v3`; every reader then opens it through `open_reader`.

## Level 5 from the Desk

`l45_files.ingest_rulings(args, cfg, *, desk=None, repo=None)` replaces the Git ruling reader.
It opens `Desk.reader(cfg.get('engine_store_path'))` in short `Store.read_snapshot()` pages —
`changes_since` for ordinary runs, `eligible_page` for a rebuild's keyset scan — and has no Git read
and no fallback to `desk-rulings.sqlite3`; `repo` is accepted and ignored. `desk.require_live()`
raises `CutoverNotLive` (CLI exit 75) before any document or L5 watermark write while the store is pre-flip.

Ordinary runs page `updated_seq` changes and advance `ingest_watermarks('l5_desk')` (`store_id`,
`cursor_int`, `chain_hash`, `rebuild_in_progress`) per page against `desk_seq_log`; a caught-up index
performs no write. `--full`,
the first post-cutover run, an interrupted rebuild, a changed store id, a rewind, or a missing or
divergent witness runs the four-phase reconciliation: capture the start witness and rebuild flag;
keyset eligible scan; tail catch-up; L5-only prune and atomic watermark commit. Source snapshots
end before index writes. The derived L5 window is 730 days
(`retention.cutoff_ms(5, ...)`), and a rebuild deletes only derived L5 rows (`desk:DR-*` and leftover
`memory/rulings/*`); authoritative `desk_rulings` rows are never trimmed.

`ruling_document` dates `modified_ts` from SQL `desk_rulings.updated_at_ms`, and `pages.finish_doc`
keeps `content_sha` (identity, fate, delivery, report, path, update clock) apart from `page_sha`
(immutable ruling and grill text): a fate or report update rewrites `meta_json` and `content_sha`
while `page_sha` and the existing vectors stay valid.

`memory.store.open_reader(cfg=None, *, path=None, timeout=10.0)` is the read-only opener for the
same index: an existing file opened `mode=ro` with `PRAGMA query_only=ON`, with no DDL, no
`journal_mode` write, no commit and no `PRAGMA incremental_vacuum`; a missing file is refused, never
created, and `Index.commit` refuses on the handle. It requires `PRAGMA user_version == 3` and raises
`IndexMigrationRequired` on a v2 file — zero fallback to `meta`, `docs.state` or `canonical_ref`.
D-2 wires it into the Desk's quotation checks in
`oc_desk.py`; D-3 makes no `oc_desk.py` edits. `oc_mem status` reports `l5_desk_seq` explicitly.

`retention.prune(..., trim_runs=True)` calls `trim_desk_runs` after successful L5 coverage.
The live protocol is required even when the scratch folder is absent; default calls to `prune`
do not trim scratch. Its clock is `finished_at_ms or started_at_ms`, strictly older than the
configured `desk_run_scratch_days` (default 30). Run-state rules are in the store table above.

## The read entry: what opening the index does

Every entry opens the index through `memory.store.open_index`, the same opener the writers use. `oc_mem.main` opens
it before any command (search, show, walk and status included); `oc_desk.cmd_rule` opens it for the quotation check
(`desk_records.evaluate`), and so does `cmd_ask_proxy` for the proxy's context. D-2 switches those
two Desk opens to D-3's `open_reader`; other CLI readers are unchanged by this unit.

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
detached ingest skips behind an active ingest lock. This paragraph describes the pre-cutover CLI:
D-2 retires its Git ruling and receipt paths; D-3 retains the detached ingest and timer entry.

## Timers

- `oc-mem-ingest.timer`: every 15 minutes at :13, :28, :43, :58 (`TimeoutStartSec=840`, idle I/O). Levels 1 to 6,
  App notes, then immediate L1 and L2 vectors and hourly L3 to L6 vectors. After publication, the
  L5 leg returns exit 75 until the protocol flip; no fallback source is used.
- `oc-mem-claims.timer`: hourly at :30 UTC, `mem claims run --no-wait` under `claims/run.lock`: one finished run a
  claims day (from 12:30 UTC). A firing exits at once when one finished that day; a running run whose Claude session
  the host reports alive waits under an hour and past it is closed through `seat_turn.close` (Dan's one-hour cutoff);
  a closed or gone run is marked `failed` with one `role:primary` notice (`oc_engine.send`), then a new run starts.
  The default window anchors on the newest `finished` run only. Its seat writes claims through
  `MemoryWriter.submit` + `complete`.

## Where it is fragile today

- **The read entry is still a writer's entry (until M1/D-2).** `open_index` opens read-write and commits; on a
  converted file every open reclaims pages. Remaining `open_index` readers can wait up to 10 s
  behind an ingest and then fail; `open_reader` avoids that write-lock wait for D-2.
- **A search can still rebuild `vectors/` (until M1).** One global `vec_generation` is bumped by `store.upsert_doc`
  when it replaces an existing document, by `embed.save_vectors` when it saves at least one vector, and by `compact`
  in the new file. The next search then rebuilds each level it scores before it answers: read-only to SQLite, a write
  to the filesystem, and a read that grows with the level.
- **Run folders and `ingest.log` still grow (until the D-4 flip and M1's trim).** `oc_desk.main` no longer scans run
  folders before writes, so historical folders no longer slow Desk commands, but they are not yet packed or trimmed
  by age before cutover; the terminal-state trim above takes over afterwards. `ingest.log` still
  grows without bound.
- **The live Git working copy stays on E: behind 9P until the Manager runs `oc.sh export relocate --to ~/nexus-data --apply`.**
  S10.5 is landed on `main` (with `gitwriter.recover` / `git-intent.json` deleted); commits move onto Linux ext4 once
  that one quiet-moment move completes.

Code: `config/memory_vocab.toml` (the closed vocabulary), `scripts/memory/vocab.py` (`load_vocab`,
`split_doc_key`, `format_doc_key`, `validate_enum`), `scripts/memory/claims_store.py` (`ClaimsStore`,
`changed_since`, `import_from_git`),
`scripts/memory/gitwriter.py` (`MemoryWriter`, `drain`, `claim_delivery`, `record_dispatched`,
`reconcile_delivery`, `resolve_delivery`, `advance_active`, `migrate_unsynced_runs_once`),
`scripts/memory/l45_files.py` (`claim_document`, `ruling_document`, `ingest_claims`, `ingest_rulings`),
`scripts/memory/store.py` (`open_index`, `open_reader`, `Index.commit`, `upsert_doc`),
`scripts/memory/retention.py` (`prune`, `trim_desk_runs`, `cutoff_ms`), `scripts/memory/vectors.py` (`source`,
`level_matrix`, `build_matrix`, `maintain`), `scripts/oc_mem.py` (`main`, `cmd_ingest`, `status_data`, `append_log`),
`scripts/oc_desk.py` (`cmd_rule`, `ingest_level5`), `scripts/record_kinds.py` (`retrieval_kind_of`),
`scripts/memory/labels.py` (`kind_of_title`), `scripts/memory/claims.py`, `scripts/memory/units.py`, units
`scripts/systemd/oc-mem-{ingest,claims}.{timer,service}`.
