# Boom standing-account and run authority

**Beacon tag:** `opc-boom` (standing-account cache, cadence, detached run owner, writer, and `--wait` paths), with the Manager App bridge and UI under `opc-pane` (`BoomBridge`, `boomModel`, `boomMount`) and socket waiting under `opc-host-callers` (`oc_socket_wait.boom_wait`).
**Related views:** [opc-addressing.md](opc-addressing.md) (CLI `oc.sh view` / NOW / Room-backed three-backend session inventory), [opc-stores.md](opc-stores.md) (all growing stores and retention owners), [opc-host-callers.md](opc-host-callers.md) (host and local polling callers), and [opc-view.md](opc-view.md) (NEXUS View render controller, separate from Boom).

**Scope:** current standing-account and build-run state authority: where Boom accounts, active/terminal run receipts, program aliases, operations, waiter witnesses, publication recovery, failed-attempt retry cooldowns, reclaimed content, and Manager App operation tracking live today, and how CLI, waiter, detached-owner, and App paths read and mutate them. This page does not cover the full NOW list or session inventory ([opc-addressing.md](opc-addressing.md)), deterministic packet assembly and TOC folding (`oc_view_story.py`), gatherer/answerer prompt composition (`oc_view_research.py`, `oc_view_answer.py`, `oc_view_sources.py`), program search (`oc_view_find.py`), or `note_writer._write_opencode`'s cold-404 model readiness replay.

**Drawn from:** the landed W4-C cutover ([ap:0OECIY] rev 2) and the W5-B.2 single-Boom-SQL-owner and fail-closed answer seam ([ap:TE5SN4]): `scripts/engine/prog/boom.py`, `scripts/engine/prog/boom_migrate.py`, `scripts/oc_boom.py`, `Room.boom*`, `BoomBridge`, and the one-time retirement of the per-program JSON state. This is the system as it runs once the unit is live; no unbuilt proposal appears here.

## Standing-account and run authority

```mermaid
flowchart TB
    subgraph CLIENTS["CLI, Waiters, and Manager App Boom Clients (Zero Private State Readers)"]
        UI["transcription-pane/static/boom.js (Desktop & /m)<br/>createModel (boomModel) · summaryBlock · paintDetailHead<br/>Renders typed failed_stage + error_code &amp; retry_eligibility<br/>(Fetch-latest vs immediately eligible Run-new-standing-account; 404 → lost)"]
        BRIDGE["transcription-pane/boom_bridge.py + server.py Handler._boom_route<br/>AppRoomHub._io: strict reader floors BEFORE domain SQL<br/>Raised or returned stale envelope (tuple included) → HTTP 503<br/>Pre-migration gate: HTTP 503 + Retry-After: 5 (boom_migration_pending)<br/>program · operation · questions · answer → read-only Room (ZERO subprocess)<br/>rebuild · ask → --operation-id dedup (400 conflict) under PaneActivity('/api/boom')<br/>mode='answer' is_standing=0 ≥1h stale → off-thread Boom.touch<br/>BoomBridge.kept &amp; BoomBridge.operations DELETED"]
        CLI["scripts/oc_view.py (--operation-id) · oc_view_now.py · oc_view_summary.py<br/>oc_view_cache.py (pure policy + blobs; cache_sweep DELETED)<br/>oc_room.py (room boom · room boom-run; exit 75 pre-migration)<br/>oc_boom.py (oc.sh boom migrate --drain 180 · oc.sh boom reclaim)"]
        WAIT["scripts/oc_socket_wait.py:boom_wait<br/>Reads Room.boom_run every 5 s (ready &amp; publication_state in published|not_needed|superseded → 0)<br/>Registers/unregisters proc_witness via Boom.register_waiter / unregister_waiter<br/>ZERO run.json I/O"]
        UI -->|"POST /api/boom"| BRIDGE
    end

    subgraph ENGINE["Engine Room SQLite (engine.sqlite3 · scripts/engine/prog/ · OWNERS['prog']='prog')"]
        ROOM["Read-Only Room Facade (Store.reader · mode=ro · ZERO writes)<br/>Room.resolve_boom_program (aliases → programs → meta_programs)<br/>Room.boom (retry_eligibility, optional body/runs/questions)<br/>Room.boom_run(run_or_op_id) (owner_alive via proc_witness, live_waiter_count)<br/>Room.boom_runs (keyset paginated limit=20)"]
        BOOM["Boom Sole Writer (scripts/engine/prog/boom.py · Store.write('prog') BEGIN IMMEDIATE + CAS)<br/>register_program (atomic handle-rename cascade · AliasConflictError)<br/>claim_run (request_sha256 · OperationConflictError · one_active join · SQLite pub-recovery)<br/>attach_owner (CAS) · record_stage &amp; record_failure (terminal-monotonic + (started_at,run_id) fence)<br/>finish_no_generation (no_generation=1, not_needed) · publish_account (superseded fence)<br/>touch (1h debounced is_standing=0) · register_waiter / unregister_waiter"]
        DB[("prog_boom_meta (migrated_v2_at)<br/>prog_boom_programs (program_uuid PK, program UNIQUE) · prog_boom_aliases<br/>prog_boom_accounts (standing partial unique, published_* vs last_attempt_*)<br/>prog_boom_runs (one_active partial unique, gatherer/writer/publication stages)<br/>prog_boom_operations (operation_id PK) · prog_boom_waiters · prog_boom_reclaim")]
        KEEP["Keeper (scripts/engine/keeper.py · ZERO disk I/O · &lt;5 ms)<br/>run_pass → Boom.step (≤8 runs, OWNER_START_GRACE_S=30 s CAS, ≤1 --publish-only child)<br/>housekeeping → _RetentionSlot('prog:boom_runs' 30d) + _PieceSlot('prog:boom_blobs' 7d)<br/>(enqueues prog_boom_reclaim; spawns ≤1 detached oc.sh boom reclaim)"]
        MIG["boom_migrate.py (oc.sh boom migrate --drain 180)<br/>Drains old run-*.lock → reads legacy JSON in place → fsyncs blobs/questions<br/>→ ONE Store.write('prog') tx + migrated_v2_at → archives *.pre-w4c-migrated"]
        ROOM --> DB
        BOOM --> DB
        KEEP -->|"SQLite + proc_witness ONLY"| DB
        MIG -->|"single-tx cutover"| DB
    end

    subgraph OWNER["Detached Off-Keeper Workers (scripts/oc_view_run.py · scripts/oc_boom.py)"]
        RUN["oc.sh view_run (--program --run | --publish-only --run)<br/>recent_messages reads Room.program(P) tenures (program.json['registry'] DELETED)<br/>note_writer.WriterError.detail_code (e18afc14 cold-404 flow UNCHANGED)<br/>summarize_one → failed_stage='writer', typed error_code (zero prose parsing)<br/>Writes+fsyncs blobs/‹run_id›.md &amp; questions/‹record_id›.json BEFORE Boom.publish_account"]
        RECLAIM["oc.sh boom reclaim --limit 32 --budget-s 10<br/>Path-confined off-keeper disk reclamation: fsyncs questions/‹record_id›.json FIRST,<br/>unlinks idle blobs/cuts/scratch, deletes idle is_standing=0 account + reclaim rows"]
    end

    subgraph BLOBS["Immutable Content Blobs &amp; Scratch on Disk (Referenced by SQLite Path + SHA-256)"]
        B_DISK[("view-summaries/v2/‹program_uuid›/<br/>blobs/‹run_id›.md (immutable body_path) · cut_path diff blob<br/>gathering.md + gathering.json (disposable) · threads.json (disposable memo)<br/>questions/‹record_id›.json (permanent history, never swept)<br/>entry.json · run.json · program.json RETIRED")]
        B_SCR[("boom-research/‹run_id›/<br/>generation_path (verified by SQLite generation_sha256, NEVER path existence)<br/>research-manifest.txt · prompt.txt · earlier/*.md")]
    end

    BRIDGE & CLI & WAIT -->|"read-only SQLite"| ROOM
    BRIDGE & CLI & WAIT -->|"atomic CAS commands"| BOOM
    BRIDGE & CLI -->|"spawn detached owner"| RUN
    KEEP -. "≤1 non-blocking Popen (--publish-only)" .-> RUN
    KEEP -. "≤1 non-blocking Popen (boom reclaim)" .-> RECLAIM
    RUN -->|"write+fsync before commit"| B_DISK & B_SCR
    RUN -->|"Boom.attach_owner / record_stage / publish_account / record_failure"| BOOM
    RECLAIM -->|"fsync questions FIRST, then unlink/rmtree"| B_DISK & B_SCR
    RECLAIM -->|"delete idle account + reclaim rows"| BOOM
    ROOM -. "body=True & include_questions=True read"| B_DISK
```

## Authority, readers and retention

- **One typed authority:** every Boom account, alias, run, operation and waiter fact lives in `engine.sqlite3` under `SCHEMA_NAME = "prog.boom"` (`scripts/engine/prog/boom.py`, `OWNERS["prog"] = "prog"`). `Boom` is the sole writer through `Store.write("prog")` (BEGIN IMMEDIATE, CAS on `version`, partial unique indexes `prog_boom_accounts_standing` and `prog_boom_runs_one_active`); `prog_boom_meta['migrated_v2_at']` gates every read and write.
- **Read-only facade:** `Room.resolve_boom_program`, `Room.boom`, `Room.boom_answer`, `Room.boom_run` and `Room.boom_runs` read through `Store.reader()` only: alias/UUID/prefix/handle resolution, typed retry eligibility, `owner_alive`/`live_waiter_count` from `proc_witness`, typed account/run projections, keyset-paginated recent runs, and the program's permanent `questions/<record_id>.json` history (including records whose `prog_boom_accounts` row reclaim already deleted). The answer path verifies content off-lock (After-Diagram 4). Before migration `Room.boom_answer` answers `boom_not_migrated`, the existing facade methods answer `boom_migration_pending`, and `oc.sh room boom`/`boom-run` exits `75`.
- **Zero-I/O Keeper:** `Keeper.run_pass` calls `Boom.step` (dead-owner recovery, `OWNER_START_GRACE_S = 30 s` attach CAS, at most one detached `--publish-only` child, `MAX_PUBLISH_RETRIES = 2`) and its housekeeping slots `prog:boom_runs` (30 days, FK/waiter-safe) and `prog:boom_blobs` (7 days, idle `is_standing=0` only). No hashing, `fsync`, `unlink` or `rmtree` runs inside the keeper; reclamation is queued and drained by the detached `oc.sh boom reclaim` child.
- **One-time cutover:** `oc.sh boom migrate --drain 180 [--dry-run]` drains pre-cutover CLI owners, reads the legacy `entry.json`/`run.json`/`program.json` (and pending `generation.json`) in place, fsyncs immutable `blobs/<run_id>.md`, `cut_path` and `questions/<record_id>.json`, commits every row plus `migrated_v2_at` in ONE transaction, and only then renames the legacy files to `*.pre-w4c-migrated`; a held lock or pre-commit crash aborts with zero writes and an idempotent rerun.
- **Content blobs, not authority:** account bodies (`blobs/<run_id>.md`), diff cuts (`cut_path`), `gathering.md`/`gathering.json` and `threads.json` are rebuildable content/memo files referenced by SQLite path and SHA-256; `questions/<record_id>.json` is permanent history and is never swept. `oc_view_cache` keeps the pure cadence policy and the blob helpers (`write_body_blob`, `read_body_blob`, `write_cut_blob`, `read_cut_blob`); `cache_sweep`, and operational reads/writes of `entry.json`, `run.json` and `program.json`, are deleted.
- **Detached owner:** `oc.sh view_run` claims through `Boom.claim_run` (canonical `request_sha256`, operation conflict, active-run join, publication recovery), reports typed stages (`gatherer_state`, `writer_state`, `publication_state`, `failed_stage`, `error_code`), writes and fsyncs the immutable blobs before `Boom.publish_account`, tolerates a newer run's publication as `superseded`, and recovers an unpublished generation through `--publish-only` with SHA-256 verification — never from a file's mere existence. `note_writer.WriterError.detail_code` and `oc_view_summary`'s `error_code` carry the typed failure; no prose is parsed.
- **CLI and waiter:** `oc.sh view` accepts `--operation-id` and exits `75` before migration; `show_answer` and `find_run` re-raise the Store's stale reader refusal even when Room returns `ok=True` with unknown coverage, so JSON/text cannot print success and waits cannot poll an unknown run. `oc_socket_wait.boom_wait` reads `Room.boom_run` every 5 s, registers its live witness through `Boom.register_waiter`, and exits `0` on a published, not-needed or superseded ready run and `4` on failure or a dead owner. No `run.json` and no `cache.lock`.
- **Manager App:** `BoomBridge` serves `program`, `operation`, `questions` and `answer` in-process through the five named `AppRoomHub` reads; `_io` opens a strict floor-checked reader before any domain SQL, and `_answer` rejects returned stale envelopes. Raised stale errors and returned stale envelopes (including either member of a program tuple) map to HTTP `503`, before rebuild/ask can dispatch. Answer metadata is SQLite-only under `_io_lock`, then the caller verifies content off-lock. Raw bridge SQL is gone. Pre-migration reads return HTTP `503` + `Retry-After: 5`; `rebuild`/`ask` still use the existing `oc.sh view` child with durable `operation_id` dedup (HTTP `400` on a changed request), and `list` retains its child. Only in-flight child bookkeeping remains in RAM — `BoomBridge.kept`, `BoomBridge.operations` and `REUSE_SECONDS` are deleted. `boom.js` renders stage-specific failure copy and retry eligibility, keeping `404 → lost`.

## After-Diagram 4: verified answer reads

```mermaid
flowchart LR
    subgraph DB["engine.sqlite3 (prog_boom_*)"]
        ACC["prog_boom_accounts<br/>+idx(program_uuid, record_id)<br/>+idx(program_uuid, published_run_id)<br/>(includes NULL record_id rows)"]
        RUN["prog_boom_runs (run_id fallback lookup)"]
    end

    subgraph API["Single Read and Verification Seam"]
        META["Boom.read_account_meta / Room.boom_answer<br/>(Boom.require_migrated fail-closed; 3-arm lookup)"]
        SHA["Boom.verify_and_load_answer (off-lock SHA-256)<br/>standing body/cut + questions/effective_record_id.json<br/>(sha256 and answerSha256; typed errors)"]
    end

    HUB["AppRoomHub.boom_answer_meta (under _io_lock)"] -->|"return and release _io_lock BEFORE disk I/O"| SHA
    BB["BoomBridge (0 raw SQL; injected Hub: 0 open_room)"] --> HUB
    CLI["oc_view_run (show_answer; _account_entry; publish)<br/>(_store_rows and StoreError: pass DELETED)"] --> META --> SHA
    DB --> META & HUB
```

The two partial indexes are schema **Step 2**, upgrading existing v1 stores. Both account-key arms use their indexes; the run arm retains `record_id` when an account was reclaimed. Multiple distinct accounts fail with `ambiguous_boom_answer_key`, a miss with `boom_answer_not_found`. Verification checks every present, non-empty `sha256`, `answerSha256` and `answer_sha256`; legacy checksum-free questions remain readable. Missing blobs, corrupt content, checksum mismatch and unreadable stores retain `blob_missing`, `blob_corrupt`, `question_sha_mismatch` and `store_unavailable`.

The joined Bridge has no standalone Room helper: all five reads require AppRoomHub. `boom_program` and `boom_questions` release the Hub I/O lock and close the reader before body/history reads; standing program reads use the same body/cut verifier as answer reads.
