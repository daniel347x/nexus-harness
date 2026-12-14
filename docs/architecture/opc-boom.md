# Boom: standing-account authority, orchestration, gatherer/answerer composition, and find

**Beacon tag:** `opc-boom` (standing-account cache, cadence, detached run owner, writer, gatherer/answerer/finder composition, and `--wait` paths), with the Manager App bridge and UI under `opc-pane` (`BoomBridge`, `boomModel`, `boomMount`) and socket waiting under `opc-host-callers` (`oc_socket_wait.boom_wait`).
**Related views:** [opc-addressing.md](opc-addressing.md) (CLI `oc.sh view` / NOW / `oc.sh engage` / Room-backed three-backend session inventory and one-way `Room.turns -> oc_claude_view.conversation` seam), [opc-stores.md](opc-stores.md) (all growing stores and retention owners), [opc-host-callers.md](opc-host-callers.md) (host and local polling callers), and [opc-view.md](opc-view.md) (NEXUS View render controller in the Manager App — separate from CLI `oc.sh view` and Boom).

**Scope (current state at commit `28dab6a91`):**
1. Standing-account and build-run state authority (`engine.sqlite3:prog_boom_*`, `scripts/engine/prog/boom.py`, `Room.boom*`, `BoomBridge`, `oc_view_run.py`, `oc_view_cache.py`, `oc_boom.py`), including off-lock verified answer reads and disk/RAM seams.
2. Research, sensitivity/no-Chinese routing, four-role seat ladders, gatherer/answerer/finder orchestration (`oc_view_research.py`, `oc_view_answer.py`, `oc_view_summary.py`, `oc_view_story.py`, `oc_view_sources.py`, `oc_view_find.py`), result-content reading, and named CLI view readers (`oc_view.py:load_program`/`program_records`).
3. Honest current-state ledger of every private store, lock file, poll, prose/root-note scrape, engine-prefix bypass, swallowed error, refusal decider, and absent/retired feature (`--exclusions` and `capture_texts` do not exist at `28dab6a91`).

---

## 1. Standing-account and run authority, detached owners, and verified answer reads

```mermaid
flowchart TB
    subgraph CLIENTS["CLI, Waiters, and Manager App Clients"]
        UI["transcription-pane/static/boom.js (Desktop & /m)<br/>createModel · summaryBlock · paintDetailHead<br/>Renders failed_stage + error_code &amp; retry_eligibility (404 -> lost)"]
        BRIDGE["transcription-pane/boom_bridge.py + server.py Handler._boom_route<br/>AppRoomHub._io: strict reader floors BEFORE domain SQL (stale -> HTTP 503)<br/>Pre-migration gate: HTTP 503 + Retry-After: 5 (boom_migration_pending)<br/>program · operation · questions · answer -> Hub reads + off-lock SHA-256 verify<br/>rebuild · ask -> spawns oc.sh view (--operation-id, 400 conflict)<br/>In-RAM state: jobs, _completed_seq, _preclaim_faults (TTL 300 s, cap 64 -> answers 502; lost on restart -> 404)<br/>Off-thread _touch_bg -> Boom.touch (1 h stale non-standing)"]
        CLI["scripts/oc_view.py (--operation-id, load_program, program_records) · oc_view_now.py<br/>oc_view_run.py (observe, request, show_answer, show_asked, wait_runs 2 s poll, --measure)<br/>oc_view_summary.py · oc_view_cache.py (policy + blobs + Cache.touch -> Boom.touch)<br/>oc_engage.py (Cache.questions) · oc_room.py (room boom/boom-run, exit 75 pre-migration)<br/>oc_boom.py (boom migrate --drain 180 · boom reclaim)"]
        WAIT["scripts/oc_socket_wait.py:boom_wait<br/>Room.boom_run every 5 s · Boom.register_waiter / unregister_waiter (proc_witness)<br/>0 on ready+(published|not_needed|superseded), 4 on failed|cancelled|dead owner, 9 on superseded"]
        UI -->|"POST /api/boom"| BRIDGE
    end

    subgraph ENGINE["Engine Room SQLite (engine.sqlite3 · scripts/engine/prog/ · OWNERS['prog']='prog')"]
        ROOM["Read-Only Room Facade (Store.reader · mode=ro · ZERO writes)<br/>Room.resolve_boom_program · Room.boom · Room.boom_run (proc_witness) · Room.boom_runs<br/>Room.boom_answer (3-arm indexed metadata; releases snapshot BEFORE off-lock SHA-256)<br/>REVERSE IMPORT: room.py:538 imports oc_view_cache.ROOT to glob questions/*.json directly"]
        BOOM["Boom Sole Writer (scripts/engine/prog/boom.py · Store.write('prog') BEGIN IMMEDIATE + CAS)<br/>register_program · claim_run (request_sha256, one_active join, SQLite pub-recovery)<br/>attach_owner (CAS + grace) · record_stage · record_failure (terminal-monotonic)<br/>finish_no_generation (ready+not_needed) · publish_account (superseded fence) · touch · waiters"]
        DB[("prog_boom_meta (migrated_v2_at) · prog_boom_programs · prog_boom_aliases<br/>prog_boom_accounts (+idx record_id, published_run_id) · prog_boom_runs (one_active)<br/>prog_boom_operations · prog_boom_waiters · prog_boom_reclaim")]
        KEEP["Keeper (scripts/engine/keeper.py · zero disk I/O)<br/>Boom.step: ≤8 runs, 30 s NULL-witness grace; unreadable witness (match is None) -> leave alone!<br/>Dead owner: ≤1 --publish-only child (MAX_PUBLISH_RETRIES=2; swallows parent attach_owner failure)<br/>housekeeping: prog:boom_runs (30 d) + prog:boom_blobs (7 d idle non-standing; queues NULL body_path to ghost accounts/ path)"]
        MIG["boom_migrate.py (oc.sh boom migrate --drain 180)<br/>Drains old run-*.lock -> fsyncs blobs/questions -> 1 tx + migrated_v2_at -> *.pre-w4c-migrated"]
        ROOM --> DB
        BOOM --> DB
        KEEP -->|"SQLite + proc_witness"| DB
        MIG -->|"single-tx cutover"| DB
    end

    subgraph OWNER["Detached Off-Keeper Workers (oc_view_run.py · oc_boom.py)"]
        RUN["oc_view_run.spawn_owner -> oc.sh view_run (--program --run | --publish-only --run)<br/>owner() takes non-blocking .locks/run-*.lock + Boom.attach_owner(replace_dead=True)<br/>publish_only() attaches witness and publishes verified draft.json only<br/>6-file flock pool .writer-{0..5}.lock (100 ms poll) for combiner &amp; sealed writer<br/>Writes+fsyncs blobs/run.md, cut.json, questions/record.json BEFORE publish_account"]
        RECLAIM["oc.sh boom reclaim --limit 32 --budget-s 10<br/>Path-confined: fsyncs questions/record.json FIRST, unlinks blobs/cuts/scratch,<br/>CAS-deletes idle is_standing=0 account + reclaim rows"]
    end

    subgraph BLOBS["Disk Content Blobs, Locks &amp; Scratch (Outside SQLite)"]
        B_DISK[("view-summaries/v2/‹program_uuid›/ (oc_view_cache.ROOT)<br/>blobs/‹run_id›.md + .cut.json · draft.json (publish_only gate)<br/>gathering.md + gathering.json · threads.json (7 d prune)<br/>questions/‹record_id›.json (permanent; read by Cache, Room &amp; Boom.verify_and_load_answer)<br/>earlier/NN.md · answer-nodes/ · .locks/‹name›.lock · .cache.lock (ACTIVE storage lock)<br/>ROOT/.writer-{0..5}.lock (6-slot writer pool)")]
        B_SCR[("boom-research/‹run_id›/ (HARD-CODED checkout path oc_view_cache.SCRATCH)<br/>research-input.json &amp; delta-input.json (REQUIRED restart-adoption freeze files)<br/>prompt.txt · research-manifest.txt · answer.md · unchecked.md · generation_path")]
    end

    BRIDGE -->|"5 Hub reads + off-lock verify"| ROOM
    BRIDGE -. "off-thread _touch_bg ONLY" .-> BOOM
    CLI & WAIT -->|"read-only SQLite"| ROOM
    CLI & WAIT -->|"atomic CAS writes"| BOOM
    BRIDGE -->|"spawn oc.sh view (rebuild/ask)"| CLI
    CLI -->|"spawn_owner (detached)"| RUN
    KEEP -. "≤1 Popen (--publish-only)" .-> RUN
    KEEP -. "≤1 Popen (boom reclaim)" .-> RECLAIM
    RUN -->|"write+fsync under .cache.lock"| B_DISK & B_SCR
    RUN -->|"attach_owner / record_stage / publish_account / record_failure"| BOOM
    RECLAIM -->|"fsync questions FIRST, then unlink/rmtree"| B_DISK & B_SCR
    RECLAIM --> BOOM
    ROOM -. "off-snapshot SHA-256 verify + direct questions/*.json glob" .-> B_DISK
```

---

## 2. Research, no-Chinese routing, gatherer/answerer/finder composition, and content readers

```mermaid
flowchart TB
    subgraph POLICY["Sensitivity &amp; Ladder Resolution (Re-Derived Per Site)"]
        CF["oc_view_research.company_facing(*handles)<br/>Room.program_sensitivity (fail-closed SensitivityUnreadableError)<br/>Called at 6 sites: observe, prepare_seats, gather_research, answer, BoomBridge, oc_engage"]
        RNC["oc_view_research.run_no_chinese(run)<br/>run['noChinese'] -> company_facing(program, strict=True) -> target (strict=False)<br/>Joined runs do NOT merge noChinese (claim_run keeps first asker's boolean)"]
        LAD["oc_view_research.seat_choices(role) + prepare_seats(run, roles)<br/>4 BOOM_ROLES: gatherer · answerer · finder · tool_gatherer<br/>Rung 0 (flag/env) -> claude_crunch.ladders (Room.allocator_ladders 'boom') -> posture bands -> built-in default<br/>Neon allowed for gatherer/answerer when neon_gate_closed() is False; FORBIDDEN for finder (background_seat_policy)<br/>DeepSeek pools picked by coldest open room; walls skipped"]
        CF --> RNC --> LAD
    end

    subgraph EXEC["Execution Routes inside oc_view_run._execute"]
        STND["Standing Account (mode='summary')<br/>_purpose_probe (root note + tenures) -> gather_program (live scry + earlier_records Docks)<br/>select_sources -> plan_build (≤300K direct full; &gt;300K gathered delta/full)<br/>_within_ceiling (700K: trim_research -> oldest-first drops -> middle crop)<br/>Sealed writer: summarize_one -> note_writer.write (Claude print or crunch OpenCode stateless)<br/>under .writer-{0..5}.lock; _execute sets failed_stage='writer'"]
        TOOL["Tool Question (mode='tools' · every hint)<br/>Foreground: follow_up (combine_questions under .writer-{0..5}.lock -> threads.json) + question_base<br/>question_action: within 1 h reuse; older/near-repeat -> _delta_generation (no gatherer; 6 triggers -> full)<br/>Full tool build (_tool_generation): offer_thread (earlier/NN.md) + other_sources (Part A/B/C)<br/>Always runs gatherer (direct ≤D job=outside; gathered &gt;D job=select) -> _within_ceiling (1.5*D)<br/>Freezes research-input.json / delta-input.json BEFORE seat launch (restart adoption gate)<br/>Runs answering seat (oc_view_answer.answer; kind='boom', program=None)"]
        FIND["Program Search (oc.sh view --find · oc_view_find.py)<br/>Private store ~/.local/state/.../view-find/ (runs/find-*.json, 6 h roots.json &amp; results.json, locks/key-*.lock)<br/>Hard-coded Workflowy lens IDs (adee3c89, 1b629c25, fe91e78a, 44437d2a) + title/note regexes<br/>Programless: NEVER calls company_facing (only --no-chinese / OC_VIEW_NO_CHINESE)"]
    end

    subgraph LIFE["Shared Claimed-Seat Lifecycle (oc_view_research.seat_lifecycle)"]
        START["Programless seat start (_start_one: program=None, parent_seat=None, kind='boom')<br/>Attributed only via child socket under gathererParent/result; NOT a program member in Meta/Room<br/>Pre-spawn neon_gate_closed refusal skips rung immediately"]
        WAIT_T["_settled(): typed done/attention/gone closes turn; live re-arms forever;<br/>unknown re-arms up to UNKNOWN_BOUND_SECONDS (3 h) -> timeout decides attention ('turn end unknown')"]
        DELIV["Deliverable check (file-backed, NEVER chat prose)<br/>Gatherer: render_manifest(manifest) usable evidence (lifts boom-local 'earlier N')<br/>Answerer: non-blank answer.md (+ verbatim unchecked.md)<br/>Clean missing deliverable -> 1 nudge turn (if backend supports follow-ups) -> else 1 fallback to rung 1<br/>trim_research: 1 ceiling trim turn on same gatherer (no nudge/fallback)"]
        START --> WAIT_T --> DELIV
    end

    subgraph READERS["Result-Content &amp; Provenance Readers"]
        RCONV["oc_view_answer.read_conversation(sid) (3-branch prefix bypass!)<br/>is_agy_handle -> oc_claude_view.agy_messages (errors -> AnswerError 'unavailable')<br/>is_claude_handle -> oc_claude_view.messages | else -> oc_client.oc_messages<br/>BYPASSES oc_claude_view.conversation -> ZERO History/full-original fallback<br/>(capture_texts &amp; --exclusions DO NOT EXIST at 28dab6a91)"]
        SPROV["oc_view_answer.seat_provenance(sid, model)<br/>Direct host RPC: oc_agy.state / claude host state / oc_client.oc_session (swallows all errors -> None, None)"]
        PUB["Publication &amp; Answer Nodes<br/>_execute / publish_only -> fsync blobs + draft.json -> Boom.publish_account<br/>keep_answer() writes 🧾 Answer node (record_kind='qa') under --keep-under parents (failure = warning line)"]
    end

    LAD --> STND & TOOL & FIND
    STND & TOOL & FIND --> START
    DELIV --> RCONV & SPROV
    RCONV & SPROV --> PUB
```

---

## 3. Authority, readers, and honest current-state ledger (`28dab6a91`)

- **One SQLite authority for Boom operational state, plus three-owner disk JSON for permanent questions:** `engine.sqlite3` (`SCHEMA_NAME = "prog.boom"`, sole writer `Boom` via `Store.write("prog")`, gated by `prog_boom_meta['migrated_v2_at']`) owns programs, aliases, accounts, runs, operations, waiters, and reclaim queues. However, permanent question files (`view-summaries/v2/<uuid>/questions/<record_id>.json`) live outside SQLite and are opened directly by **three** readers: `oc_view_cache.Cache`, `Room._read_permanent_questions` (`scripts/engine/room.py:531-558`, which dynamically imports `oc_view_cache.ROOT` at `:538`), and `Boom.verify_and_load_answer` (`scripts/engine/prog/boom.py:512-517`).
- **Active lock files and probes:**
  - `.cache.lock` (`oc_view_cache.py:450-451`) IS active around multi-file saves (`gathering.md`/`gathering.json`, `threads.json`, question writes); `.locks/<name>.lock` (`:447-448`) guards `run-`, `marker-`, and `answer-` mutual exclusion (non-blocking `run-` lock is what stops a second detached owner).
  - `.writer-{0..5}.lock` (`oc_view_run.py:1646-1667`) is a 6-file non-blocking `flock` pool polled every 100 ms by `follow_up` (`combine_questions`) and `_execute` (`summarize_one`).
  - `oc_view_find._locked("key-<k>")` (`oc_view_find.py:694-703`) guards find reuse/start/collect under `~/.local/state/opencode-companion/view-find/locks/`.
- **In-RAM state that decides answers (`BoomBridge`):** `BoomBridge` (`transcription-pane/boom_bridge.py:305-308`) holds `jobs`, `_completed_seq`, and `_preclaim_faults` (TTL 300 s, cap 64). When a spawned `rebuild`/`ask` child dies before admitting `prog_boom_operations`, `_preclaim_faults` answers `mode='operation'` polls with `state='done'` + HTTP 502 (`:548-554`); an App restart loses that entry so the same poll returns HTTP 404 (`:560`). On requests, `BoomBridge` makes zero SQLite CAS writes — only the off-thread hourly `_touch_bg` calls `Boom.touch` (`:104-114, 483-501`).
- **Detached owner, recovery, and Keeper fail-open:**
  - `oc_view_run.spawn_owner` (`oc_view_run.py:577-585`) spawns detached `oc.sh view_run`; `request` attaches its PID/witness via `Boom.attach_owner`, and `owner()` re-attaches with `replace_dead=True`.
  - `Boom.step` (`boom.py:1263-1360`) scans at most 8 non-terminal runs, fails NULL-witness `launching` runs past 30 s, leaves runs with an **unreadable** witness (`match is None`) alone (`:1299-1300`), and spawns at most one detached `oc.sh view_run --publish-only` child (`MAX_PUBLISH_RETRIES = 2`), swallowing any parent-side `attach_owner` failure (`:1320-1334`) because `publish_only` (`oc_view_run.py:3266-3323`) attaches on entry. Only `draft.json` verified against `generation_sha256` is published.
  - `Boom.sweep_idle_blobs` (`boom.py:1464-1470`) queues `root/<uuid>/accounts/<key>` when `body_path IS NULL` (a ghost path nothing writes; `reclaim_step` unlinks `missing_ok` and CAS-deletes the account).
- **Hard-coded scratch roots & adoption freeze files:** `oc_view_cache.SCRATCH` (`oc_view_cache.py:31`) and `oc_view_find.SCRATCH` (`oc_view_find.py:54`) are literal `/mnt/e/.../oc-scratch/opencode-companion/...` paths. `research-input.json` and `delta-input.json` are load-bearing: a restarted owner adopts a claimed seat only if the freeze file exists.
- **Caller identity split & Neon-asker-is-Dan consequence:** `oc_view_run._caller_now` (`oc_view_run.py:588-594`, `:623`, `:1421-1423`) and `oc_view_find` (`oc_view_find.py:1024-1031`) check Claude and `OPENCODE_SESSION_ID` but omit `AGY_CONTEXT_EXECUTION_ID`. A Neon asker therefore gets `callerSession=None` → `asker_of` returns `kind="unknown"` (`oc_view_run.py:612-634`) → `agent_asker` treats `DAN_ASKERS = {"manager", "fork", "unknown"}` (`oc_view_cache.py:170`) as Dan, storing a Neon agent's question as Dan's.
- **Root-note & prose scrapes in CLI view and find:**
  - `oc_view.program_records` (`oc_view.py:799-867`) reads `seed.skyview`, newest `sessions[]` row's Briefs, `seal`, and Room's `stage_config_handle`, **swallows Room policy failures silently** (`:838-839`), and parses `quick_state` from the root note's YAML even when Room answered (`:855-857`). `oc_view.load_program` (`:1190-1362`) reads live `node.read` and falls back to the root note's `program_interface.sessions` mirror when Room is unreadable (`:1216-1220`).
  - `oc_view_run._tenures` (`:393-396`) falls back to `Room.program`'s `detail.get("registry")` when `Room.tenures` is empty, and swallows errors as "no messages".
  - `oc_view_find` scrapes Workflowy via hard-coded lens IDs (`adee3c89`, `1b629c25`, `fe91e78a`, `44437d2a`) and regexes `Manager-Session-NNN`, `ROUTE:`, `Programs:`, and `Worker:` from headings and notes (`oc_view_find.py:57-63, 171-300`), serving stale `roots.json`/`results.json` (6 h TTL) on error.
- **Polls, timeouts, and refusals:** `wait_runs` polls every 2 s (`oc_view_run.py:3099-3109`); `boom_wait` every 5 s (`oc_socket_wait.py:41`); `manager_call` polls transcripts every 0.25 s up to 5 s (`oc_view_now.py:2028, 2145-2152`) to cap foreground Manager text waits at 30 s; `_settled` uses a 3 h timeout (`UNKNOWN_BOUND_SECONDS`) to turn `unknown` into `attention` (`oc_view_research.py:71-79, 1407-1441`). Stale Room reader envelopes re-raise so CLI `--asked`/`--answer`/`--wait-on` exit 75 (`oc_view_run.py:2953-2959, 3034-3041`; `oc_view.py:2315-2322`) and `BoomBridge` answers HTTP 503.
- **Absent / dead seams at `28dab6a91`:** `--exclusions` does not exist anywhere in code; `oc_view_answer.capture_texts` was deleted (asserted absent by `test_oc_view_answer.py:714`); `Cache.backfill_questions`/`ensure_question` (`oc_view_cache.py:624-631`) and `oc_view.registry_pointer` (`oc_view.py:785-790`) are no-op stubs; `--standalone` is warned and ignored on new runs (`oc_view.py:2388-2389`).
