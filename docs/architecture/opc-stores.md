# Every store the harness grows: writer, readers, retention and owner today

**Beacon tag:** `opc-stores` (the writers and retention owners named here). Each store's
own architecture stays with its topic: `opc-data-map` ([data map](opc-data-map.md)), `opc-host-store`
([host store](opc-host-store.md)), `opc-history`
([History](opc-host-store.md), *Retention and permanent copies*), `opc-neon-host`
([Neon](opc-neon-host.md)), `opc-backup` ([backups](opc-backup.md)), `opc-archive`
([Workflowy archiving](opc-archive.md)), `opc-workflowy-size`
([Workflowy size](opc-workflowy-size.md)), `opc-pty` ([PTY daemon](opc-pty.md)),
`opc-runtime-code` ([the runtime store](opc-runtime-code.md), *What the runtime store
keeps*). How a conversation leaves the live stores of all three runtimes, and what of
Neon's nothing reaches, is in [the trim](opc-trim.md).

**Store-seam baseline & tag-to-diagram pointers:** the engine Store schema, version, and
ownership seam below is drawn from committed `d2/part2` at
`075bed7ddebd05bf6a65d8e3f07fefa5e48645fa` (tree
`74b39b38d62aebe579f1790960c3d12909b82ed5`, P1 merged). The pytest test-isolation seam
(`scripts/conftest.py`) is drawn in *Test-suite isolation seam* below from committed
`d2/int-w3` at `6faeb5fc4c69891d85d6eaa115f0852c9766d44d` (tree
`00f586742e12c329da53db7191d108b72cd18013`; `scripts/conftest.py` blob
`44497c839b5576cd4a99d2a080341e223a33af28`, byte-identical to 2g-a `f8dfe21a0`). Pointers:
`opc-stores` → `docs/architecture/opc-stores.md` (including `scripts/conftest.py` test
isolation); `opc-data-map` → `docs/architecture/opc-data-map.md`; `opc-engine` Store
entries (`scripts/engine/store.py`) → covered across both diagrams. Other rows and sections
retain their prior baseline until their owning units replace them.

**Scope:** one view of every store that grows with use: what writes it, what reads it,
what (if anything) ever deletes from it, which unit runs that, and its backup group.
"Owner" means the code that decides retention today; "none" means no code path deletes
by age or size. This page holds no sizes: sizes and growth rates are measured
separately.

## Writers, stores and retention

```mermaid
flowchart LR
    subgraph Writers
        OCS["OpenCode service (:4096)"]
        Host["Claude host process<br/>(claude_host.sh; Store)"]
        AgyCLI["Antigravity CLI (Neon native)"]
        Usage["oc_usage_db.build (15 min)<br/>usage_db_quota.sample (5 min)<br/>user timers"]
        Hist["oc_history.capture<br/>oc-history-capture.timer (15 min)"]
        Eng["oc-engine.service keeper (5 s pass)<br/>Close.step deletes cleared cursors; legacy empty blocked cursors drain 128/pass"]
        Open["Store.open F1 admission (before mkdir/connect/schema)<br/>refuses /mnt/, canonical live path in tests, unadmitted Git checkouts<br/>reads no restore marker · private paths &amp; Store.reader unaffected"]
        Mem["oc.sh mem ingest / embed timers"]
        Cap["oc-memory-cap-watch.service"]
        Daemon["NEXUS daemon node.export<br/>(archive_daily, carry_forward)"]
        Exp["oc_export (oc-export.timer)"]
        Pty["opencode-pty daemon"]
        Proxy["payload proxy :4097<br/>(stream_observation tap)"]
        Cond["conductor_bookkeeping<br/>OperationJournal"]
        Views["oc_view_cache content blobs · oc_telemetry · oc.sh boom reclaim"]
        Prog["ProgramCards · oc_seal_ledger · SealQueue · CardsStore · ReportsStore · RowsStore · ForkReports · RelayStore<br/>(ProgRecords, scripts/engine/prog/; scripts/engine/seats/forks.py; scripts/engine/relay/;<br/>writes prog_cards/prog_owed*/prog_reports*/prog_bookkeeping_rows/prog_ledger_items, seats_fork_*, relay_* (16 tables + relay_meta) in engine.sqlite3)"]
        Pub["published_source.py"]
        WT["workers · Conductors<br/>(git worktree add)"]
        Seat["oc_seat quick starts<br/>(record_first_input)"]
        Bak["backup.engine · backup.decisions<br/>(wsl-backup-* timers · oc.sh backup)"]
        V2W["V2Updater<br/>(manager-v2, one writer thread · 3 s delta tick)"]
    end
    subgraph Stores
        ODB[("opencode.db")]
        LED[("usage.sqlite v6<br/>30 days of detail + daily totals<br/>(additive typed columns · tap_observations.match_kind ·<br/>tap_state; readers on connect(..., readonly=True))")]
        HDB[("host.sqlite3 + WAL<br/>(control-only; typed agy_* control tables)")]
        RUN[("~/.claude/projects transcripts<br/>+ host run folders")]
        AGY[("Antigravity native store<br/>conversations/, brain/,<br/>the shared summaries index")]
        HIS[("history/archive.sqlite3 (v3/v4: sessions, bodies, session_turns, facts, units)<br/>+ full originals")]
        ENG[("engine.sqlite3")]
        PRG[("engine.sqlite3<br/>prog_records / prog_meta<br/>+ prog.{cards,reports,rows} · seats_fork_* · relay_* (16 tables + relay_meta)<br/>(6 lean kinds; records/cards/bookkeeping/relay migrated_at gates)")]
        IDX[("memory index.sqlite3<br/>v3 · + vectors/ + state")]
        CLMDB[("memory/claims.sqlite3<br/>truth: 9 tables, Group P")]
        CAPDB[("memory-cap events.sqlite3")]
        WFA[("ManagerLibrary\\workflowy\\*.json")]
        ND[("nexus-data Git<br/>(+ root & unit manifest.json)")]
        OUT[("shell .out files<br/>(OpenCode: 7 days)")]
        TOOL[("OpenCode tool-output/<br/>(OpenCode: 7 days) + snapshot/")]
        TAP[("openai-usage-YYYY-MM-DD.jsonl")]
        CB[("conductor-bookkeeping/")]
        VS[("view-summaries/v2 Boom blobs + telemetry/<br/>(Boom reclaim: 7-day idle blobs;<br/>questions/*.json permanent)")]
        RTS[("/var/lib/opencode-companion/runtime<br/>(store:runtime-source)")]
        WTD[("~/oc-worktrees + E: oc-worktrees<br/>(scratch:worktrees)")]
        FI[("first-inputs/<br/>(7 days by file age)")]
        BDEC[("backup/decisions/<br/>(90 days consumed + applied credits)")]
        V2DB[("manager-v2/v2.sqlite3 (Companion Store #10)<br/>derived UI read model: sessions, turns, cursors")]
        BAK[("E:\\WSL-Backup + Library set")]
    end
    OCS --> ODB
    Host --> HDB
    Host --> RUN
    AgyCLI --> AGY
    Host -- "agy_put" --> HDB
    Usage --> LED
    Hist --> HIS
    Eng --> Open --> ENG
    Prog --> PRG
    Mem --> IDX
    Mem --> CLMDB
    Cap --> CAPDB
    Daemon --> WFA
    Exp --> ND
    Pty --> OUT
    OCS --> TOOL
    Proxy --> TAP
    Cond --> CB
    Views --> VS
    Pub --> RTS
    WT --> WTD
    Seat --> FI
    Bak --> BDEC
    Bak --> BAK
    V2W --> V2DB
    V2W -.->|"read-only delta"| RUN & ODB & AGY & ENG
    Hist -.->|"fail-closed active references before forget"| ENG & HDB
```

## Retention owners

| Store | Writer | Main readers | What deletes from it (owner) | Run by | Backup |
|---|---|---|---|---|---|
| `~/.local/share/opencode/opencode.db` | the OpenCode service (outside this repository) | read-only: `oc_search`, `opencode_parts`, `usage_db_sources.ingest_opencode`, `oc_view_now`, `oc_strands` | session `DELETE /api/session/{id}` only, through `history_trim.run` (`OpenCodeTrim`, invoked by `oc_history.sweep` / CLI) after `history_trim.plan` (sealed age starts at the later of the seal and Keep activation; Keep or a program ★ holds it, and new programs are not starred at birth; freestanding and program-idle rules stay) and a verified full original | `oc-history-sweep.timer`, daily and independent of the App; its installer also carries capture and census | B (15 min, daily; Library daily, logins emptied) |
| `~/.local/state/opencode-companion/usage.sqlite` | `oc_usage_db.build`, `usage_db_quota.sample` | `usage_totals`; exact quota witnesses; the fixed allocator demand snapshot; Tokens, lines and relay views (read-only `usage_db_store.connect(..., readonly=True)`; reads `config/{tool_taxonomy,repo_path_kinds}.toml`) | `usage_db_horizon.fold`: detail past 30 days becomes daily totals by provider, model, program, role and account, one session transaction and mark at a time; readings past 45 days keep six-hour cell edges by source and validity; one conversion to incremental vacuum, then page reclaim. Schema v6 is strictly additive (typed `sessions`/`programs`/`calls`/`quota_readings`/`session_lines` columns, `tap_observations.match_kind`, `tap_state`), leaving every pre-cutover row immutable. The first apply waits for the App to contain reader commit `dc0212d9`, then latches | daily at the end of the existing build; atomic `usage-horizon/status.json` feeds `usage:horizon`; Library copy keeps 14 days plus monthly | E (6 h) + `oc_usage_db.backup` |
| `claude-headless/host.sqlite3` + WAL | the Claude host's `Store` | the host's Readers and the App through host calls; the ledger's receipts | `Host.maintain_working_store` (1 s idle-gated pass: receipts 30 days after closure, resolved escalations 30 days, quota checks 90 days, finished observer reports 7 days; `workflowy_invocations` and `background_task_inputs` are wiped at generation exit) and Neon closure slices, `Host.forget` (whole conversations History has verified), `history_host_prune` (15-minute closed-and-captured sweep; fail-closed on `Room.active_session_references`, `first_launched_at` and host open-escalation health), `Store.reclaim_pages`; WAL capped at 64 MiB; `VACUUM` only in a guarded restart's `--compact-store` | the host's own loop; `oc-history-capture.timer` for the prune | F (6 h; Library weekly) |
| `agy_*` typed control tables (in `host.sqlite3`): `agy_sessions`, `agy_sends`, `agy_sources`, `agy_delivery`, `agy_live`, with `agy_events` (native-hook offsets only), `agy_event_order`, `agy_cards`, `agy_versions`, `agy_backfill`, `agy_meta` | `Store.agy_put` / `agy_put_encoded` | host reads (`agy_reads.answer`), History capture, the ledger's Neon import | `Host.closure_slice` retires a closed-with-proof generation's `agy_live` hook, hook_sha, delivered batch and answered control rows; `Host.maintain_working_store` expires `agy_sends` 30 days after closure and `agy_events` after 30 days; `Host.forget_neon` deletes the execution's `agy_sends`, `agy_sources`, `agy_delivery`, `agy_live`, `agy_events` and `agy_event_order` rows and its run folder, the tombstone record and `agy_versions` row staying. Both forget verbs are advertised by the running host, so Neon rows are judged by R1–R7 like Claude's | the host's own loop; `oc-history-sweep.timer` | F (6 h; Library weekly) |
| `manager-v2/v2.sqlite3` (Companion Store #10) | `V2Updater` (one writer thread, 3 s delta tick) | `V2Reader` (one serialized `mode=ro` connection; in-memory Room snapshots) | `V2Updater`'s atomic 30-day prune cleans `sessions`, `cursors`, caches and its reader LRU; a verified export writes `ManagerLibrary/manager-v2/v2-YYYY-MM.jsonl.gz` | the V2 service (:9912) | **V** (15 min + daily; 30-day rolling Library export) |
| `~/.claude/projects/` + host run folders | Claude Code natively; the host's launch | History capture, memory, `oc_claude_view` | `Host.retire_generation_stdout` truncates an ended generation's `stdout.bin` only after its exact auth witness is durable in `sessions.prior_generations_json` (`launch.json`, `stdin.bin` and `stderr.bin` stay); `Host.remove_forget_files` deletes the rest after `history_trim.run` verified the original | the host on its own loop; as History's trim for the forget | C (15 min changed, daily; Library daily delta + weekly transcripts) |
| Neon run folders (`claude-headless/antigravity/‹host_uuid›/`, incl. `generation-‹N›/hooks.bin`) | the host's channel files (`antigravity.py` appends `hooks.bin`); `agy` writes its `native-acp.log` there | the host's `Runtime`, `agy_context.Transcript`, `oc_telemetry.agy_steps` (`hooks.bin`) | `Host.remove_neon_files`, in the Neon forget's background deleter, after History's verified original | as History's trim | C (15 min changed, daily; Library daily delta + weekly transcripts) |
| Antigravity's native store, `~/.gemini/antigravity-cli/`: `conversations/‹id›.db`, `brain/‹id›/`, `annotations/`, and the shared `conversation_summaries.db`, `cache/conversation_metadata.json`, `jetbox_summaries_proto.pb` | the `agy` binary only | `agy` itself (a startup reconciliation of the summaries index, seen in its log); History's original copies one conversation's `.db` and `brain/`; the census reads the index's header and counts `.db` names | **none active today.** `Host.remove_neon_files` deletes nothing here; `history_trim.NeonTrim.unnamed` stays gated until the host advertises `forget_native` (not yet implemented); `agy`'s own `conversations clean` is never called; History's restore is the only writer of ours and replaces nothing. See [the trim](opc-trim.md) | — | **C** (15 min changed, daily; Library daily delta + weekly transcripts) captures optional `conversations/`, `brain/`, `annotations/`; shared index/cache files (`conversation_summaries.db`, `cache/`, `jetbox_summaries_proto.pb`) are not in any group |
| `history/archive.sqlite3` + full originals | `oc_history.capture` → `write_session` (schema v3 / archive v4); `oc.sh history migrate` (metadata-only v2→v3, no `bodies` decompression); `oc.sh history backfill-turns`; `history_trim._write_originals` before a trim | the App's History, `oc_search`, the engine feeds, `history_trim`, `oc_view_find`, and memory L1 (`l1_history` reads `s.role='manager'` and persisted `session_turns` on V4); an unmigrated v2 fails closed with `ArchiveMigrationRequired` | none: permanent (rows are marked pruned, not removed); originals permanent; the sweep removes day-old hidden publication temps only | `oc-history-capture.timer` (15 min); `oc-history-sweep.timer` (daily export and trim; atomic `trim-status.json` for `history:trim`) | D (15 min, daily); Library monthly v3/v4 images carrying `session_turns`, `rebuild` restores v1–v4 parity |
| `engine/engine.sqlite3` | `Store.write` callers: keeper, Boom CLI/App owners, Allocator, `MarkStore`, `ForkReports` (`seats`), `CardsStore`/`ReportsStore`/`RowsStore` (`prog`), and `RelayStore` (`relay`) | Meta, Seats, Switchboard, read-only Room (including Boom, Mark, allocator, fork, card/Owed/report/row and relay questions), AppRoomHub/App routes, `history_trim`, `oc_carry_forward`, `memory/app_notes`, `oc.sh engine`, `return_lanes.py`, `conductor_bookkeeping.py`, and `plugins/relay-leg-guard.ts` | One round-robin housekeeping step per pass: existing 500-of-2,000 indexed engine/Mail steps; bounded allocator retention and detached artifact reclaim; Boom runs retain 30 days with FK/waiter protection and idle non-standing accounts/blobs retain 7 days before detached reclaim; bookkeeping slots remain SQLite-only. Mark rows never age out and every explicit change stays in history. Role pruning, History facts and Meta kinds/carriers retain separate passes | `oc-engine.service` | **N** (dedicated SQLite: 15 min, daily; Library daily; census `store:engine`; `backup.vault.restore_in_place` still writes `restore-marker.json` (`engine-restore-marker/1`), while at `075bed7dd` `Store.open` reads no restore marker and `ENGINE_SCHEMA` Step 10 drops `engine_restore_receipts` — see [backups](opc-backup.md)) |
| `engine.sqlite3` `prog_records` + `prog_meta` | `ProgRecords` (`scripts/engine/prog/`), the sole `prog_*` writer; `ProgramCards`, `oc_seal_ledger` and `SealQueue` write through it | `ProgramCards`' local sections, `oc_seal_ledger`, `Room.seal*`/`Room.prog_records`, the Manager App `SealQueue`, and `pane_program_cards`' O(1) witnesses | `SealQueue`'s `queue_mutate` prunes finished `seal_request` entries past `KEEP_FINISHED = 400` inside the same transaction; no age deleter removes record rows; `program-seals.jsonl` and `seal-queue.json` are retired | `oc-engine.service` (keeper and CLI) and the App's SealQueue | **N** (the `engine.sqlite3` SQLite group: 15 min, daily; Library daily) |
| `engine.sqlite3` `prog.{cards,reports,rows}` + `seats.forks` + `relay_*` | `CardsStore`/`ReportsStore`/`RowsStore`, `ForkReports`, and `RelayStore` (typed CAS APIs on `Store.write` for the `prog`, `seats` and `relay` modules) | `Room.{card*,owed,reports,bookkeeping_rows,ledger_items}`, `Room.{fork_report,fork_reports}`, `Room.relay_*`, `AppRoomHub`/`pane_program_cards`, `oc_carry_forward`, `oc_engage`, `oc_html`, `conductor_bookkeeping`, `return_lanes.py`, `plugins/relay-leg-guard.ts` | no age deleter; `SealQueue` prunes finished `seal_request` entries past `KEEP_FINISHED = 400`; immutable format-3 relay artifacts stay under `SCRATCH/relay/<CORE>/` by SHA-256 | `oc-engine.service` and `AppRoomHub` | **N** (the `engine.sqlite3` SQLite group: 15 min, daily; Library daily) |
| `ManagerLibrary/app-marks/program-cards/<CORE>.json` | **retired** (one-time `oc.sh room cards migrate` input only; zero live writer) | none: card readers answer from `prog.*` | — | — | lives in the Library |
| `~/.local/state/opencode-companion/relay/<CORE>.json` + `.lock` | **retired** (one-time `oc.sh relay migrate` input only; zero live writer) | none: relay readers answer from `relay_*` | — | — | — |
| memory `index.sqlite3` + `vectors/` (`~/.cache/opencode-companion/memory/`, schema v3) | `oc.sh mem ingest` / `embed` | `oc.sh mem search`, Desk quotation check | `memory/retention.prune`: per-level windows `L1 none · L2 2y · L3 180d · L4 none · L5 2y · L6 none` delete aged-out docs whole and refresh `vectors/`; census lines `store:memory-index` (42 GB) and `store:memory-vectors` (10 GB); typed `index_manifest`/`ingest_watermarks`/`source_watermarks`, atomic `migrate_v2_to_v3` | `oc-mem-*` timers (`cmd_ingest`) | M (daily; Library newest 3) |
| memory `claims.sqlite3` (`~/.local/state/opencode-companion/memory/`) | `ClaimsStore` — the claim writer (`oc-mem-claims.timer`), `oc_desk`/`gitwriter` S10 renders and the one-time `oc.sh mem claims import-legacy` | `oc.sh mem claims list`, `l45_files.ingest_claims`, `gitwriter`'s one-way S10 renderer | none: durable authority (`store:memory-claims`, 500 MB line); the 9-table schema keeps a topic's `slug`/`title`/`updated_at_ms` and a quote's `claim_id`/`ord`/`ref`/`quote_text` only | `oc-mem-claims.timer`, `oc-mem-ingest.timer` | **P** (6 h + daily, `6h:4, daily:14, weekly:4`; `in_place_enabled: true`) |
| `~/.local/state/opencode-companion/memory/` (`desk/runs/`, `desk/requests/`, `ingest.log`) | `oc_mem`, `oc_desk`, `oc-mem-claims` | Desk runs, delivery queue, diagnostics | mapped as `store:memory-state` (1 GB) and `memory:trim`; its census entry excludes `claims.sqlite3*` so `store:memory-claims` counts the claims authority once; state-folder pruner not built yet | — | **S** (daily delta) for `memory/desk`; `ingest.log` is ephemeral (`*.log`) |
| `memory-cap/events.sqlite3` | `oc_memory_cap.watch` | `oc_memory_cap.status` | `oc_memory_cap.prune`: command rows older than 7 days whose cgroup is gone | `oc-memory-cap-watch.service` | **S** (daily delta) |
| `history/host-rows.sqlite3` | `RememberedHostRows` (rewritten each walk) | the trim plan | rewritten whole; derived | History capture | none (`history/` is `known_ephemeral`; only `archive.sqlite3` is Group D) |
| `ManagerLibrary\workflowy\*.json` | the NEXUS daemon's `node.export` | the daemon (all loaded into memory), memory L2 | none: permanent, names never reused | the daily archive | lives in the Library |
| `ManagerLibrary\app-marks\` (the retired W5-A mark set) | none: `oc.sh room mark import-legacy` reads it once | `oc.sh room mark parity` only; no live reader answers from it | `--archive-legacy` moves only the 11 retired documents/folders (`session-pins`, `sidebar-showcase`, `program-bookmarks`, `session-notes`, `session-names`, `view-saved`, `view-roots`, `model-choices`, `item-tags`, `round-reads/`, `item-favorites/`) and `recovery/` to `app-marks-pre-w5a-archive/`; the co-residents are now retired besides `first-messages.json`: `program-cards/` (Tail Packet 3, one-time `oc.sh room cards migrate` input) and `program-seals.jsonl`/`seal-queue.json` all moved into `engine.sqlite3`, leaving only `first-messages.json` outside it | Manager, once, at the W5-A cutover | lives in the Library |
| nexus-data | `oc_export` + `oc_export_manifest` (atomic `‹unit›/manifest.json` + root `manifest.json` in the same commit), one-time `oc.sh export manifest-backfill`; `memory/gitwriter` | `oc_export`, `oc_desk.proxy_context`, `memory.l3_nexus` (O(1) via the manifests, fail-closed `ManifestMissingError`), `oc_html`/`phone_links_server` (`artifact_dir`), Git, `oc.sh export status` | none (Git history) | `oc-export.timer` | K + Library capsule (newest 3) |
| `~/.local/share/opencode/shell/*/*.out` | the opencode-pty daemon | OpenCode | OpenCode 2.4.5's `shell-output-cleanup` (`core/src/shell.ts:55, 196–245`): files of shells not running, mtime past 7 days; outlive session DELETE until then | the OpenCode service, hourly | not backed up |
| `~/.local/share/opencode/tool-output/` | the OpenCode service (`ToolOutput`: results too large to send inline) | the model, by path | OpenCode 2.4.5's `ToolOutput.cleanup` (`core/src/tool-output.ts:15, 48–56`): mtime past 7 days | the OpenCode service, at start and hourly while files remain | not backed up |
| `~/.local/share/opencode/snapshot/` | the OpenCode service (worktree snapshots) | OpenCode | none found in 2.4.5's `core/src/snapshot.ts` | — | not backed up |
| `~/.local/state/opencode-companion/openai-usage-YYYY-MM-DD.jsonl` | the proxy's sole tap writer (`stream_observation._write_usage`), by UTC write date | `oc_usage_db.build`; diagnostics share `usage_db_sources.tap_files()` | `usage_db_sources.retire_tap_files`: a day at least 7 days old leaves only after committed ingest reaches EOF and it is unchanged for 24 hours; `oc.sh usage_db retire_tap` retires the legacy single file once drained | each build, after ingest commits | **S** (daily delta: `openai-usage-*.jsonl`) |
| `~/.local/state/opencode-companion/conductor-bookkeeping/‹program›/` | `conductor_bookkeeping.OperationJournal` (one folder per operation) | the bookkeeping runtime; finished repeats read `journal.json` first | final receipt cuts input to identity; `pack_finished` repairs old cuts, abandons sealed unfinished operations and packs folders after 14 days or History's completed program trim into verified monthly Library files; unsealed unfinished inputs and whole return projections stay | `execute_step`, `execute_handoff` at the finish; `oc-census.service` daily pack before census; `history_trim.run` at the completed trim; `pack-status.json` feeds `bookkeeping:cut` | **S** (daily delta); monthly packs live in the Library |
| `~/.local/state/opencode-companion/view-summaries/v2/` | `oc_view_cache` (immutable `blobs/<run_id>.md`, `cut_path`, `gathering.md`/`gathering.json`, `threads.json`) and the detached Boom owner (`oc_view_run`) | `oc.sh view`, `Room.boom*`, the App's Boom views, `oc_socket_wait.boom_wait` | `Keeper` retention enqueues → `prog_boom_reclaim` → `oc.sh boom reclaim`: idle `is_standing=0` content blobs and scratch at 7 days (`IDLE_SECONDS`), run/account rows at 30 days; `questions/<record_id>.json` permanent by contract (the boom's history, never swept). Retired: `entry.json`/`run.json`/`program.json` migrated into `prog_boom_*` and archived as `*.pre-w4c-migrated` | on use; the Keeper queues and the detached `oc.sh boom reclaim` deletes | **S** (daily delta) for `view-summaries/v2/questions`; rest of `view-summaries/` is `known_ephemeral` |
| `~/.local/state/opencode-companion/telemetry/` | `oc_telemetry` (parsed-message cache per session) | `oc.sh telemetry`, the App's program views | `oc_telemetry.cache_sweep`: entries idle 7 days, superseded or with removed sources, every six hours | on use | none (`known_ephemeral`) |
| `/var/lib/opencode-companion/runtime` (`store:runtime-source`) | `published_source.py` (`select_published` / `materialize`: per-commit trees hardlinked to `blobs/`); every Python run from a tree adds that tree's own `__pycache__/*.pyc`, which no other tree shares | `scripts/oc.sh`, `source_entry.sh`, every unit and service; what pins a tree is in [the runtime store](opc-runtime-code.md) | `SourceStore.prune`, daily, in the census's unit: a tree nothing resolved for 24 hours, no live process runs from and `opencode.json` does not name (gated on host `context_tool_rebind` and App `/api/pane-quiet` carrying `1d0394b2`, then latched), plus >1 h dead-PID `.pruning-`/`.staging-` folders and >24 h single-link blobs; mapped as `store:runtime-source` (windowed, 4 GB, 2,000,000-entry walk ceiling) and `runtime:prune` | `oc-census.service` (`oc.sh source prune --worktrees`; `runtime-prune/status.json`) | not backed up (re-materialized from Git) |
| `~/.local/state/opencode-companion/first-inputs/‹id›.json` | `oc_seat.record_first_input`, one file a quick start, all three runtimes | `finish_first_input`, the seat's socket lookup | the same writer: at each new record it removes files older than 7 days by file age (`FIRST_INPUT_DAYS`); not a member of any full original | every quick start | none (`known_ephemeral`) |
| `~/.local/state/opencode-companion/backup/decisions/` (`store:backup-decisions`) | `backup.decisions` (`create_decision`, `reconcile_admitted`, `consume_shrink_credits`) | `backup.engine`, `backup.vault`, `delete_guard`, `oc_census` | `_prune_old_records_locked` and `_prune_shrink_credits_locked`: `consumed/` decisions, `receipts/`, and applied `shrink-credits.json` entries older than 90 days | on write under `decisions.lock` | none (`backup/` is `known_ephemeral`; delete receipts mirror to `E:\WSL-Backup\receipts\deletes\`) |
| `~/oc-worktrees` and `E:\__daniel347x\__Dan_Root\__repos\oc-worktrees` (`scratch:worktrees`) | workers and Conductors (`git worktree add`) | active worker sessions | the same pass (`SourceStore.prune_worktrees`, daily for `~/oc-worktrees`, Sunday census step for E: `oc-worktrees`): the merged, clean (`__pycache__`/`.pytest_cache`-only) worktree of a program sealed seven days, by unforced `git worktree remove` and `git branch -d`; unsealed, unmerged, dirty and unknown folders are kept and counted (`worktrees_kept`, `worktrees_unknown`) | `oc-census.service` (daily `~/oc-worktrees`; Sunday E: `oc-worktrees`) | not backed up (scratch) |
| `E:\WSL-Backup\` and the Library set | `backup.engine.run_tier`, `run_library` (via `oc_backup.py`) | `oc.sh backup status`, verify, restore | `backup.engine.plan_thinning` and `plan_library_thinning` (unconditional per-domain keep-ladders with Last-Good Pin; a latched alarm in `receipts/alarms.json` pauses only its own domain) | `wsl-backup-*` timers (six independent system timers) | — |
| Workflowy itself | every agent and Dan | everyone | the daily archive and `carry_forward` only | `oc-archive-daily.timer` | G (nodes cache, hourly) |

## The engine store's schema, version and ownership seam (at `d2/part2` `075bed7dd`)

Drawn strictly from `scripts/engine/store.py` at committed `d2/part2` `075bed7ddebd05bf6a65d8e3f07fefa5e48645fa`
(tree `74b39b38d62aebe579f1790960c3d12909b82ed5`, P1 merged). P2's `engine/state/schema.py` DDL, `"state"`
schema entry, and `cutover` table are not built at this commit.

- **F1 open admission and `ENGINE_SCHEMA` Step 10:** `Store.open` enforces F1's three refusals (`/mnt/`, canonical
  live path in a test process, unadmitted Git checkout via `_is_unadmitted_git_checkout`) before any `mkdir`,
  `sqlite3.connect`, pragmas (`WAL`, `FULL`, `busy_timeout`, `foreign_keys=ON`), or schema step, and reads no
  restore marker (`RESTORE_MARKER_NAME`, `_consume_restore_marker`, and `Store.restore_marker_state` are removed).
  `Store.__init__` creates `engine_schema` if absent, hydrates existing rows first without mutating a pre-v9
  database, validates every existing row name against `SCHEMA_CODE_VERSIONS` (`StoreError` on any unlisted name)
  and every positive `min_writer_version` (`StaleBuildError`), then adds missing floor columns (`_FLOOR_STEPS`)
  and runs `ENGINE_SCHEMA` (steps 1–9 empty; breaking step 10 drops `engine_once`, `engine_heartbeat`,
  `engine_events`, and `engine_restore_receipts` and sets `engine` writer/reader floors to `10/10`). `Act`
  (`intend`/`done`/`release`), `Store.once`, `Store.event`/`Tx.event`, `OUTBOX_WRITES`, and `CODE_SCHEMA_MODULES`
  are removed.
- **Static literal `SCHEMA_CODE_VERSIONS`:** maps 32 admitted `engine_schema` names literally to
  `(version, "kept" | "retired")` — **11 `"kept"`** (`engine: 10`, `seats.forks: 1`, `desk: 3`, `alloc: 3`,
  `mark: 2`, `prog.records: 2`, `prog.boom: 2`, `prog.cards: 1`, `prog.reports: 1`, `relay: 1`, `warm: 1`;
  `"state"` is not yet listed) and **21 `"retired"`** at pin versions (`seats.{tenures,duties,coverage,recoveries,mirror,waits,queue}`,
  `meta.{index,closes,records}`, `sb.{cursor,switch,actions,commitments,mirror,watches}`, `msg`, `strand`, `dk`,
  `prog.{bookkeeping,rows}`). `_static_code_version` does no lazy import and has no default `0`: any unlisted
  `engine_schema` name raises `StoreError` unconditionally.
- **`Store.schema`, `Store.write` (B2) and SQLite authorizer:** `Store.schema(name, steps, min_writer_version=0,
  min_reader_version=0)` requires `name` to be `"kept"` in `SCHEMA_CODE_VERSIONS` (unlisted or `"retired"` raises
  `StoreError`), keeps the WO-2 no-op fast path, and applies steps + floor updates atomically inside
  `Store.write(module)`. `Store.write(module)` validates its argument before `BEGIN IMMEDIATE`: ONLY one module in
  `MODULES` (9: `engine`, `state`, `seats`, `desk`, `alloc`, `mark`, `prog`, `relay`, `warm`) or one exact 2-tuple
  in `ALLOWED_MODULE_PAIRS` (`("desk", "state")`, `("alloc", "state")`), with subset-only nesting. Inside the
  outermost `BEGIN IMMEDIATE` (B2), `_enforce_writer_floors` validates every `engine_schema` row against
  `SCHEMA_CODE_VERSIONS` (`StoreError`) and checks positive `min_writer_version` floors for `"engine"` and `wanted`
  (`StaleBuildError`), rolling back with zero bytes written on refusal. `Store._authorize` enforces exact-table
  ownership for `state` (`programs`, `sessions`, `messages`), `warm` (`warm_bases`), and `seats`
  (`seats_fork_reports`, `seats_fork_programs`), and `<module>_*` prefix ownership for `engine`, `desk`, `alloc`,
  `mark`, `prog`, `relay`; `SQLITE_REINDEX` is authorized via `_stmt_created_indexes` and a pre-prepare
  `sqlite_master` `index -> tbl_name` lookup before any `sqlite_` skip.
- **Reader check and downstream exit/HTTP mapping:** `Store.reader` (`mode=ro`) calls `Store.check_reader_floors()`,
  reading every `engine_schema` row (pre-v9 included): pass 1 validates every row name against `SCHEMA_CODE_VERSIONS`
  (unconditional `StoreError`, closing `db` in `Store.reader`), and pass 2 checks positive `min_reader_version`
  floors (`StaleBuildError`, keeping `db` open unless `raise_on_stale=True` so `Room` answers
  `coverage: {"store": "stale_build"}` on every query). `scripts/_oc_cli_run.py` converts unhandled
  `StaleBuildError` to CLI exit `75`, `Keeper` closes its store and exits `75` (`RestartPreventExitStatus=75`),
  and the Manager Apps (`AppRoomHub` / `BoomBridge`) answer HTTP `503`.

```mermaid
flowchart LR
    subgraph OPEN["Store.open / Store.__init__"]
        F1["F1 live-path guard (before mkdir/connect)<br/>refuses /mnt/, tests, unadmitted checkouts<br/>reads no restore marker"]
        INIT["Store.__init__: hydrate engine_schema first<br/>check all rows vs SCHEMA_CODE_VERSIONS &amp; writer floors<br/>then add missing floor cols + ENGINE_SCHEMA step 10<br/>(drops engine_once/heartbeat/events/restore_receipts; floors 10/10)"]
        F1 --> INIT
    end

    subgraph WRITERS["Writer Entry Points"]
        S["Store.schema(name, steps, min_writer=0, min_reader=0)<br/>requires status == 'kept' · WO-2 fast path · atomic floor upsert"]
        W["Store.write(module | pair)<br/>pre-BEGIN check: 9 MODULES or 2 ALLOWED_MODULE_PAIRS<br/>('desk','state') | ('alloc','state') · subset-only nesting"]
        B2["Outermost BEGIN IMMEDIATE (B2)<br/>_enforce_writer_floors over all engine_schema rows"]
        S --> W --> B2
    end

    SCV["SCHEMA_CODE_VERSIONS (static literal dict)<br/>11 kept (no 'state' yet) + 21 retired at pins<br/>no lazy import · no default 0"]

    AUTH["Store._authorize (SQLite authorizer)<br/>exact tables: state{programs,sessions,messages},<br/>warm{warm_bases}, seats{seats_fork_reports,seats_fork_programs}<br/>prefix &lt;mod&gt;_*: engine, desk, alloc, mark, prog, relay<br/>REINDEX via _stmt_created_indexes + sqlite_master map"]

    INIT --> SCV
    S --> SCV
    B2 --> SCV
    SCV -->|"unlisted name (or retired in schema())"| SE["StoreError<br/>(rollback / db closed · nothing written)"]
    SCV -->|"code_version &lt; disk min_writer_version"| SBE["StaleBuildError<br/>(rollback · CLI/Keeper exit 75 · App 503)"]
    B2 -->|"admitted"| AUTH --> DB[("engine.sqlite3 WAL<br/>engine_schema floors 10/10")]

    R["Store.reader (mode=ro) / Room<br/>Store.check_reader_floors() on all engine_schema rows"] --> SCV
    R -->|"unlisted name"| SE
    R -->|"code_version &lt; min_reader_version"| COV["StaleBuildError → Room coverage: store = stale_build<br/>(reader stays open unless raise_on_stale=True)"]
    R -->|"current"| DB
```

## The gaps, read off this table

- No age or size limit at all: Antigravity's native store (every conversation's `.db` and
  `brain/` folder and the shared summaries index: no deleter active yet — `NeonTrim.unnamed`
  waits on `forget_native`, see [the trim](opc-trim.md)), History's archive,
  `~/.local/state/opencode-companion/memory/` (`store:memory-state`, awaiting state-folder
  trim), the Workflowy archive files, OpenCode's `snapshot/`, and `view-summaries/v2/questions/`
  (the Boom's permanent question history).
- Bounded by History's rule (R1–R7, daily, on its own timer): OpenCode's sessions, the
  Claude transcripts and run folders, the host's Claude control rows, and since the Neon forget the
  `agy_*` rows and Neon run folders. A forgotten Neon execution's tombstone stays.
  Independent control TTLs and generation-exit wipes bound the hot host tables;
  V2 rolls sessions older than 30 days into its verified Library export.
- Bounded by per-level windows: `memory index.sqlite3` and `vectors/`
  (`L1 none · L2 2y · L3 180d · L4 none · L5 2y · L6 none`; census lines 42 GB and 10 GB).
- Bounded by age, outside this repository: OpenCode 2.4.5 deletes shell `.out` and
  `tool-output/` files past 7 days and releases those shells' pipes in the PTY daemon;
  whether the daemon's memory levels off past day 7 is still being observed (see
  [PTY](opc-pty.md)).
- Bounded by idleness here: the `view-summaries/v2` Boom content blobs and scratch (7 days, via `Keeper`
  → `prog_boom_reclaim` → `oc.sh boom reclaim`; question history excepted) and the `telemetry/` cache
  (7 days, `oc_telemetry.cache_sweep`).
- `opencode.db` shrinks only by whole-session deletes, in History's daily sweep
  (`oc-history-sweep.timer`, independent of the App).
- Every backup group's copy count is bounded; the bytes per copy follow the store.

## The census: how a store gets a line, and who reads it

```mermaid
flowchart TD
    T["oc-census.timer, daily 19:30 UTC<br/>oc-census.service"]
    Pack["oc.sh step --pack<br/>(the bookkeeping folder's daily pack; its failure is ignored)"]
    Prune["oc.sh source prune --worktrees<br/>(its failure is ignored)"]
    Table["config/census.json: the limits table<br/>one entry a line: id, kind, paths or source, way, line,<br/>judged_from, owner, basis; plus the measured roots and a revision"]
    Measure["oc_census.measure, read-only, idle I/O priority<br/>SQLite: the file's 100-byte header, never an open<br/>folders: one walk, hardlinks counted once,<br/>stopped at 200,000 entries, or at a line's own ceiling<br/>processes: resident set through adapters.os_probes.list_processes<br/>owners: Room.health()['host'] and Room.closes (read-time staleness),<br/>status records, strict backup-health/2 receipts/health.json,<br/>archive-daily-receipt/1, vitals, backup:unaccounted, store:backup-decisions"]
    Room["Room (read-only):<br/>programs · holder('primary') · health()['host'] · closes"]
    Roots["every top-level entry under the measured roots<br/>is an implicit line, listed or not"]
    Judge["oc_census.judge, by each line's way<br/>windowed: over its line, and its rule's last run<br/>slow: 7-day growth; archive: reported<br/>alarm: its threshold; before judged_from: nothing raised"]
    Report["census/‹date›.json, 60 days kept"]
    Intake["oc.sh standing item raise / clear<br/>one item per crossed line, to the line's owner"]
    Mgr["oc.sh managers: the Stores line<br/>(oc_managers.stores_health reads the newest report)"]
    Weekly["Sundays, outside the daily run:<br/>source prune --e-worktrees (E: worktrees)<br/>census --tables store:host:neon (a backup copy, dbstat)<br/>census --weekly (the folders behind 9P)"]

    T --> Pack --> Prune --> Measure
    Table --> Measure
    Room --> Measure
    Measure --> Roots --> Judge
    Measure --> Judge --> Report
    Judge --> Intake
    Report --> Mgr
    T --> Weekly --> Report
```

The census measures and reports; it deletes nothing but its own old reports. A store is
mapped when it has an entry in `config/census.json` or sits under a measured root; it is
bounded only when some owner in the table above deletes from it. `oc_census.tables` discovers
every `kind == "sqlite"` Catalog group through `_sqlite_backup_groups` — Groups `N`, `P` and
any future SQLite group, never a hardcoded letter set. One place mapped here still
has no deleter today: Antigravity's native store (inside `store:neon`, and the whole of
`store:neon-index`).

**The census reads the Engine Room, never a side path (W7):** program statuses come from
`Room.programs(include_sealed=True)` and the primary seat from `Room.holder("primary")`
(never `scripts/.oc_config.json`); host health and lifecycle come from
`Room.health()["host"]` and `Room.closes()` with read-time wall-clock staleness, so a
keeper stopped for two hours reads `unknown` and keeps an open alarm instead of turning
green with `rss_bytes=0`; the process table comes from `adapters.os_probes.list_processes`
(zero local `/proc` sampling); the backup truth is strictly `receipts/health.json` with
`"schema": "backup-health/2"` (a missing, unreadable or misschema file is `unknown`, never
a legacy `last-success.json`/`library-*.json` fallback); release events come from
`archive-daily-receipt/1`; and the repository path follows `backup.catalog`'s strict
`~/.config/opencode-companion/export.json` rule (`default_source` only when that file is
absent, any existing broken file failing closed).

## Test-suite isolation seam (`scripts/conftest.py`, at `d2/int-w3` `6faeb5fc4`)

Drawn strictly from committed `d2/int-w3` `6faeb5fc4c69891d85d6eaa115f0852c9766d44d` (tree
`00f586742e12c329da53db7191d108b72cd18013`; `scripts/conftest.py` blob
`44497c839b5576cd4a99d2a080341e223a33af28`, byte-identical to Unit 2 2g-a `f8dfe21a0`, where
`_no_live_meta` was retired). This is the committed **Before** seam: all 25 autouse fixtures
execute eagerly on every test setup in `scripts/`, and no deferred `sys.meta_path` import
guard exists at this commit.

### Session hooks, SQLite audit-hook owner, protections, and fixture cleanup

```mermaid
flowchart TD
    subgraph RUNNER["Runner &amp; Pytest Session Hooks (scripts/run_tests.sh + scripts/conftest.py)"]
        SH["scripts/run_tests.sh<br/>OC_TEST_ISOLATION=1 · OC_ENGINE_DIR=$run/engine-isolated<br/>TMPDIR=$run/tmp · unset PYTHONPATH AGY_SCRIPTS"]
        CFG["pytest_configure (:162)<br/>1) _install_live_engine_store_guard() once per process<br/>2) register exclusive &amp; slow markers<br/>3) xdist: isolate TMPDIR/&lt;worker&gt; &amp; reset tempfile.tempdir"]
        COL["pytest_collection_modifyitems (:179, tryfirst=True)<br/>marks EXCLUSIVE (:48, 29 entries; 2 name deleted tests)<br/>with @pytest.mark.exclusive for --parallel pass 2"]
        SH --> CFG --> COL
    end

    subgraph AUDIT["Live Engine Store Audit-Hook Owner (process-wide, irremovable)"]
        INST["_install_live_engine_store_guard (:143)<br/>reads engine.store._canonical_live_path() once<br/>binds _LIVE_ENGINE_STORE · calls sys.addaudithook"]
        HOOK["_refuse_live_engine_store (:130)<br/>intercepts CPython 'sqlite3.connect' before open<br/>_sqlite_file (:104) normalizes str/bytes/PathLike/file: URI<br/>(ignores '', ':memory:', mode=memory)<br/>target == _LIVE_ENGINE_STORE -&gt; append _LIVE_ENGINE_STORE_OPENS<br/>raise LiveEngineStoreRefused (refuses, never redirects)"]
        F1["Store.open F1 admission (scripts/engine/store.py:453)<br/>refuses canonical live path in tests before sqlite3.connect;<br/>audit hook additionally catches Store.reader() &amp; ad-hoc connect()"]
        INST --> HOOK
        F1 -.->|"complements"| HOOK
    end

    subgraph PROTECT["Per-Test Autouse Protections (25 autouse fixtures + 1 session socket fixture)"]
        ENGSTORE["_private_engine_store (:267) [broken eager import: oc_inbox_agent]<br/>OC_ENGINE_DIR=tmp_path/engine · delenv OC_STANDING_ROLES (raising=False)<br/>OC_ENGINE_SENDS='off' -&gt; Door._adapter uses _Off (refuses cc-/ses_/agy- sends &amp; host lifecycle)<br/>patches oc_inbox_agent._SEATS = opened (per-test dict)"]
        STAND["_private_standing_agent_state (:258) [broken eager import: oc_inbox_agent]<br/>oc_allocator_agent.STATE_DIR = tmp_path/allocator-agent<br/>oc_inbox_agent.STATE_DIR = tmp_path/inbox-agent"]
        SPAWN["Spawn &amp; detached-child protections<br/>_no_live_card_queue_child (:193) [broken eager import: oc_allocator_queue]<br/>  -&gt; inert oc_allocator_queue.card_done (stops program_cards.py:1396 detached Popen)<br/>_no_live_switchboard_verb (:400) -&gt; refuses oc_switchboard.VERB (stops run_verb subprocess)<br/>_no_live_meter_wake (:418) -&gt; private oc_usage_wake.WAKE_DIR + inert _SPAWN"]
        WFY["_no_live_workflowy_daemon (:373) [broken eager imports: oc_common, oc_view]<br/>patches BOTH oc_view._mcp_url &amp; oc_common._mcp_url -&gt; fixture_only()<br/>(oc_common.py:68-73 binds _mcp_url directly from oc_view)<br/>requires WORKFLOWY_MCP_URL else raises RuntimeError before dialing daemon"]
        DAEMON["Host, quota, resolver, History &amp; doorbell protections<br/>_no_live_claude_host (:232) + _no_claude_host_socket (:227, session):<br/>  OC_CLAUDE_HOST_SOCKET=nonexistent sock · delenv OC_CLAUDE_BACKEND (raising=False)<br/>_no_live_neon_quota (:24): NATIVE_STATE, HOST_DB, offline _native_command<br/>_no_live_account_selection (:354) &amp; _no_live_quota_usage (:366): oc_backend offline<br/>_no_live_conductor_resolution (:390): refuses observer_recovery.resolve_current_conductor<br/>_scratch_history_settings (:212): tmp_path_factory JSON, OC_SESSION_HISTORY_CONFIG, DEFAULTS<br/>_no_live_doorbell_registry (:250) -&gt; _clear_caller_session_env (:237, service_env delenv) + OC_DOORBELL_DIR<br/>_no_live_crunch_policy (:319): claude_crunch._read = {}"]
        ENVONLY["Env-only private-state &amp; switch-off fixtures (10 fixtures)<br/>OC_NEON_LOGIN_PATH · OC_STREAM_NATIVE_ROOT · OC_MEMORY_STATE_DIR<br/>OC_ALLOCATOR_STATE · OC_SEAT_POSTURE='off' · OC_STATUS_PAGE='off' + delenv OC_DELIVERY_TABLE<br/>OC_FIRST_INPUT_DIR · OC_ARCHIVE_LEDGER · OC_EXPORT_SETTINGS · OC_BASE_WARM_DIR"]
    end

    subgraph CLEANUP["Per-Test Teardown &amp; Session-Finish Cleanup"]
        SEATS_TD["_private_engine_store teardown (:283-285)<br/>plain loop: for seats in opened.values(): seats.store.close(); opened.clear()<br/>(prevents FD leaks past select() 1023; no per-store exception isolation)"]
        OPEN_TD["_no_live_engine_store_open (:289)<br/>records before=len(_LIVE_ENGINE_STORE_OPENS) at setup;<br/>teardown calls _fail_on_live_engine_store_opens(before) -&gt; pytest.fail even if swallowed"]
        MP_TD["pytest monkeypatch teardown<br/>restores all patched attrs, oc_history_settings.DEFAULTS,<br/>and env vars (incl. 4 retained delenv(..., raising=False) sites: :234,:246,:278,:332)"]
        SFIN["pytest_sessionfinish (:296)<br/>any unconsumed _LIVE_ENGINE_STORE_OPENS (collection / session hook)<br/>prints to stderr and forces session.exitstatus = TESTS_FAILED"]
    end

    CFG --> INST
    COL --> ENGSTORE & STAND & SPAWN & WFY & DAEMON & ENVONLY
    ENGSTORE --> SEATS_TD
    HOOK -.->|"records refusals"| OPEN_TD
    HOOK -.->|"unconsumed refusals"| SFIN
    SEATS_TD --> MP_TD
    OPEN_TD --> SFIN
```

### Eager fixture import graph (at `d2/int-w3` `6faeb5fc4`)

Every test collected under `scripts/` triggers all 25 autouse fixtures during setup. Across
`pytest_configure` and 13 autouse fixtures, `scripts/conftest.py` eagerly imports 14 local
modules. Ten resolve cleanly at `6faeb5fc4`; four fail unconditionally because transitive
top-level imports still reference deleted `engine.meta` or `engine.seats.batch` modules,
blocking ordinary test setup across the suite before any test body executes.

```mermaid
flowchart LR
    subgraph OK_FIX["Fixtures &amp; Hooks Whose Eager Imports Resolve Cleanly (10 local modules)"]
        F_CFG["pytest_configure -&gt; engine.store"]
        F_NEON["_no_live_neon_quota -&gt; oc_usage_neon"]
        F_HIST["_scratch_history_settings -&gt; oc_history_settings"]
        F_DB["_no_live_doorbell_registry -&gt; service_env"]
        F_CR["_no_live_crunch_policy -&gt; claude_crunch"]
        F_BE["_no_live_account_selection / _no_live_quota_usage -&gt; oc_backend"]
        F_OR["_no_live_conductor_resolution -&gt; claude_headless.observer_recovery"]
        F_SB["_no_live_switchboard_verb -&gt; oc_switchboard"]
        F_WK["_no_live_meter_wake -&gt; oc_usage_wake"]
        F_AA["_private_standing_agent_state -&gt; oc_allocator_agent (OK half)"]
    end

    subgraph BRK_FIX["Four Autouse Fixtures Blocked by Eager Top-Level Imports at 6faeb5fc4"]
        FX1["_no_live_card_queue_child (:193)<br/>patches oc_allocator_queue.card_done"]
        FX2["_private_standing_agent_state (:258)<br/>patches oc_inbox_agent.STATE_DIR"]
        FX3["_private_engine_store (:267)<br/>patches oc_inbox_agent._SEATS + teardown close"]
        FX4["_no_live_workflowy_daemon (:373)<br/>patches oc_view._mcp_url &amp; oc_common._mcp_url"]
    end

    subgraph MODS["Eagerly Imported Modules &amp; Transitive Chains"]
        M_AQ["oc_allocator_queue.py<br/>(:26 oc_common · :27 oc_posture)"]
        M_POS["oc_posture.py<br/>(:40-41 engine.meta · :42 oc_common)"]
        M_INB["oc_inbox_agent.py<br/>(:117,118,120 engine.seats.batch · :119 engine.meta.rules)"]
        M_COM["oc_common.py<br/>(:68-73 from oc_view import ..., _mcp_url)"]
        M_VIEW["oc_view.py<br/>(:244-245 oc_claude_view)"]
        M_CV["oc_claude_view.py<br/>(:64 from engine.meta import rules)"]
    end

    subgraph DEL["Deleted Modules at 6faeb5fc4 (Honest Red Edges)"]
        D_META["engine.meta / engine.meta.rules<br/>(Unit 9 via oc_claude_view;<br/>Unit 6 via oc_posture;<br/>Unit 8 / L4 via oc_inbox_agent)"]
        D_BATCH["engine.seats.batch<br/>(Unit 8 / L4 via oc_inbox_agent)"]
    end

    FX1 -->|"import oc_allocator_queue"| M_AQ
    M_AQ -->|":26"| M_COM
    M_AQ -->|":27"| M_POS
    M_POS -->|":42"| M_COM
    M_POS -->|":40-41"| D_META

    FX2 -->|"import oc_inbox_agent"| M_INB
    FX3 -->|"import oc_inbox_agent"| M_INB
    M_INB -->|":117,118,120"| D_BATCH
    M_INB -->|":119"| D_META

    FX4 -->|"import oc_common"| M_COM
    FX4 -->|"import oc_view"| M_VIEW
    M_COM -->|":68-73"| M_VIEW
    M_VIEW -->|":244-245"| M_CV
    M_CV -->|":64"| D_META
```

- **Audit-hook and teardown facts (`:96–176, :288–301`):** `_LIVE_ENGINE_STORE` is bound once
  per process from `engine.store._canonical_live_path()` (OS account `pw_dir`, independent of
  `HOME`/`XDG`). `sys.addaudithook(_refuse_live_engine_store)` cannot be removed once installed.
  Every refused open is appended to `_LIVE_ENGINE_STORE_OPENS` before raising
  `LiveEngineStoreRefused`; `_no_live_engine_store_open` consumes its per-test slice and calls
  `pytest.fail` even if code under test catches the exception, and `pytest_sessionfinish` fails
  the run if any refusal occurred outside a test.
- **Four changed fixture interfaces (`:193–196, :258–263, :267–285, :373–386`):** none of the
  four target modules (`oc_allocator_queue`, `oc_inbox_agent`, `oc_view`, `oc_common`) invokes
  the guarded live operations at module import time. Because `oc_common.py:68–73` binds
  `_mcp_url` directly from `oc_view`, `_no_live_workflowy_daemon` patches both modules. Because
  `oc_inbox_agent.seats()` caches one `Seats` instance per store path in `_SEATS` for the life
  of the process, `_private_engine_store` swaps `_SEATS` to a per-test `dict` and closes each
  `seats.store` at teardown to avoid exhausting `select()`'s 1023-FD ceiling. All four
  `monkeypatch.delenv(..., raising=False)` calls sit in retained env-clearing guards
  (`:234` `OC_CLAUDE_BACKEND`, `:246` inherited caller session env, `:278` `OC_STANDING_ROLES`,
  `:332` `OC_DELIVERY_TABLE`).
- **Sibling isolation surfaces outside `scripts/conftest.py` (unmodified here):**
  `transcription-pane/tests/conftest.py` carries its own `_private_engine_store` (also eagerly
  importing `oc_inbox_agent`), `no_live_neon_quota_reads`, `no_live_crunch_policy`, and
  `owned_claude_list_followers` (under `.nexusignore`'d `tests/`); `scripts/claude_rig/host_main.py`
  mirrors live-path cutoffs for scratch scale-rig host runs.
