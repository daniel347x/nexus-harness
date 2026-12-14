# Host persistence, `host.sqlite3` schema, `meta` keys, durability and retention

**Beacon tag:** `opc-host-store`.
**Related diagrams:** [host core, front door and health](opc-host-core.md) (`opc-host-core`),
[Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`),
[Neon host](opc-neon-host.md) (`opc-neon-host`),
[trim and History](opc-trim.md) (`opc-history`),
[stores and retention](opc-stores.md) (`opc-stores`).

**Drawn from:** committed `opencode-companion` baseline `28dab6a910b22852c71fc774cf05a14f3e9d78cb` (source facts only, not an attestation of code loaded by resident processes). This page inventories every table and `meta` key in `host.sqlite3`, every durability and retention boundary, and every private side file honestly, and proposes no new mechanism. Paths below are relative to `scripts/claude_headless/` unless stated otherwise.

`host.sqlite3` is a **control-only** WAL SQLite store (`PRAGMA journal_size_limit = 64 MiB`, `auto_vacuum = INCREMENTAL` on fresh files, `synchronous = FULL` inline or `NORMAL` under group sync). It holds **no conversation journal, display rows, or native bodies**: `Store.__init__` (`store.py:447–459, 515–518, 637–638, 1099–1101`) drops all v1 payload tables (`events`, `working_store`, `rows`, `row_parts`, `row_keys`, `row_diagnostics`, `row_incidents`, `row_sets`, `inventory_duplicates_seen`, `permissions`, `incidents`, `watch_coverage`, `watch_notices`, `task_inputs`, `agy_records`) and unlinks `rows.sqlite3*`. Conversation bodies live in native Claude JSONL transcripts and Neon `transcript_full.jsonl` files (read by `ClaudeReader` and `scripts/adapters/agy_transcript.py`; pure display metadata lives in `scripts/session_display.py`). OpenCode's `opencode.db` belongs to its own service.

## 1. Stores, tables and write owners

```mermaid
flowchart TB
    Claude["Claude Code process<br/>native transcript in ~/.claude/projects"]
    CIn["NativeSession and Supervisor<br/>send, project, permission/Workflowy,<br/>control, result, escalation, recovery"]
    Raw["Claude generation files<br/>stdin.bin, stdout.bin (truncated after auth_witness),<br/>stderr.bin, launch.json, prompt.md, owner.lock"]
    Store["Store.batch / Store.commit<br/>sole host.sqlite3 writer connection"]
    subgraph HostDB["host.sqlite3 (27 tables + sqlite_sequence; control-only)"]
        Sessions["sessions (Claude registry + phase-2 cols:<br/>first_turn_at, prior_generations_json,<br/>stdin_closed_generation, pending_native_requests_json)"]
        Effects["receipts (accepted_seq, body_sha256), controls,<br/>escalations, workflowy_invocations,<br/>recoveries, results"]
        Service["quota_checks, observations (observations_by_owner),<br/>observer_recoveries (restart recipes, sid='')"]
        Derived["stream_ends, background_task_inputs (≤64 KiB)"]
        Catalog["cards (19 indexes), catalog_meta (13 keys)"]
        Agenda["agenda (6 kinds), meta.agenda_through"]
        Meta["meta (16 keys / key families)<br/>identity, receipt_seq, sync_*, agenda_through,<br/>lifecycle.neon_gate, native_surface.unknown,<br/>login-expiry:*, warn_stdio, compaction gen, ..."]
        NeonDB["agy_sessions, agy_sends, agy_sources,<br/>agy_delivery, agy_live (5 typed control tables)"]
        NeonCards["agy_versions (4 indexes), agy_cards,<br/>agy_backfill (card/ordered/forgotten), agy_meta (4 keys)"]
        NeonOrder["agy_event_order (body-free byte ranges)<br/>+ agy_receipts_by_acceptance index on agy_sends"]
        NeonEvents["agy_events (AUTOINCREMENT; native-hook offsets only)"]
    end
    Neon["Neon Runtime / Native / Delivery / Transcript<br/>ACP, hooks, native observation, neon_gate, drain"]
    NFiles["antigravity/&lt;host_uuid&gt;/ folders<br/>hooks.bin, stdin/stdout/stderr, generation-1/system-prompt.txt,<br/>delivery original.bin + manifests, owner.lock"]
    Maintain["Host.maintain_working_store (20 ms slice / 1 s tick)<br/>Neon closure_slice, forgotten observations,<br/>7d observer_recoveries, 30d/90d expire_control_step,<br/>adaptive 5 ms idle-gated reclaim_pages"]
    Compact["Guarded restart.py compact_store (--compact-store)<br/>offline auto_vacuum=INCREMENTAL + VACUUM<br/>(checks Claude owners &amp; host.lock ONLY, not Neon ACP!)"]
    Reads["Core or read-only Reader workers (mode=ro)<br/>Catalog questions/v1, Store reads, agy_reads.answer"]
    DirectRO["Direct RO SQLite readers OUTSIDE host<br/>accounts.known_login_expiry (meta + recoveries)<br/>restart_state.read_operations* (observer_recoveries, agenda, meta)<br/>agy_transcript.read_synthetic_steps (agy_sends, agy_sources)<br/>pane launchRow (sessions, agy_sessions) · engine/mark/migrate.py"]

    Claude --> CIn
    Claude --> Raw
    Raw --> CIn --> Store
    Store --> Sessions
    Store --> Effects
    Store --> Service
    Store --> Derived
    Store --> Meta
    Sessions -->|"record_hook, same txn"| Catalog
    Effects -->|"journal_hook, same txn"| Agenda
    Service -->|"journal_hook, same txn"| Agenda
    Neon --> NFiles
    Neon -->|"agy_put / agy_put_encoded / agy_event / meta_put"| Store
    Store --> NeonDB
    Store --> NeonEvents
    Store -->|"changed agy_put sets card=0"| NeonCards
    NeonCards -->|"newest write first"| Publisher["Runtime.card_publisher / backfill_tick<br/>card_body in worker thread (mode=ro)"]
    Publisher -->|"Runtime.store_card CAS (deferred)"| Store
    Store -->|"agy_index_entries in obs txn"| NeonOrder
    NeonCards -->|"ordered=0"| Rebuild["Runtime.backfill_tick → agy_order_rebuild<br/>order_plan off-loop; ≤500-row batches; agy_order_sweep"]
    Rebuild --> NeonOrder
    Maintain -->|"deferred batches"| NeonDB
    Maintain -->|"deferred batches"| Effects
    Maintain -->|"reclaim_pages(64), deferred"| Store
    Compact -->|"offline VACUUM"| HostDB
    Catalog --> Reads
    Effects --> Reads
    NeonDB --> Reads
    NeonCards --> Reads
    NeonOrder --> Reads
    HostDB -.-> DirectRO
```

### Complete `host.sqlite3` table inventory (`28dab6a91`)

| Group | Table | Schema / Key / Indexes (`store.py`, `catalog/schema.py`, `agenda.py`) | Sole writer(s) | Readers & retention / expiry |
|---|---|---|---|---|
| **Shared** | `meta` | `(key PK, value)` (`store.py:294`) | `Store`, `Host`, `Syncer`, `Agenda`, `Supervisor`, `Register`, `Runtime`, `RestartLifecycle` | See complete `meta` key inventory below; 16 keys/families, several read directly RO outside host. |
| **Claude core** | `sessions` | `(sid PK, record, first_turn_at, prior_generations_json, stdin_closed_generation, pending_native_requests_json)` (`store.py:295–299, 624–627`) | `Store._write_session`, `upsert_generation_auth`, `stamp_generation_end`, `mark_first_turn`, `_retire_generation_rows` | `Host`, `Catalog`, `Reader`, `oc_claude_usage`, `pane` launchRow. Tombstone kept forever after `Host.forget`; `Host.reinstate` lifts tombstone. |
| **Claude core** | `receipts` | `(sid, mid PK, body, body_sha256, queued, accepted_seq, created_at, generation, delivered_kind, is_primary, delivered_seq)` + partial index `receipts_by_accepted(sid, queued, accepted_seq) WHERE queued=1` (`store.py:520–543, 629–630`) | `Store.admit_receipt` (increments `meta.receipt_seq`), `Store.put('receipts', ...)` | `Store.get_receipt` / `_receipt_read` (rehydrates `submitted=original`), `Store.inputs`, `Catalog.questions.session`. Deleted by `Host.forget` (`FORGET_TABLES`) or `expire_control_step` 30 d after session closure. |
| **Claude core** | `controls` | `(sid, rid PK, body)` (`store.py:302`) | `Store.put('controls', ...)` | `Host.dispatch('control_receipt')`, `controls.py`, `adoption.py`. Terminal controls wiped on `Store.retire_generation`, `Host.forget`, or `expire_control_step`. |
| **Claude core** | `escalations` | `(sid, id PK, kind, status CHECK('open','resolved'), detail_json, created_at, resolved_at)` + `escalations_by_session(sid, status)` (`store.py:304–309, 425–434`) | `Store.incident` / `Supervisor.incident` / `resolve_incident`, `phase1_control_schema` | `Host.dispatch('health')` (`open_escalations`, `open_escalation_sessions`), `incident`, `history_host_prune` (fail-closed gate). Deleted by `Host.forget` or `expire_control_step` 30 d after `resolved_at`. |
| **Claude core** | `workflowy_invocations` | `(sid, generation, invocation_id PK, request_id, signature, input_raw, outcomes_json)` (`store.py:310–314`) | `Store.workflowy_invocation_put` (`store.py:587`), `phase1_control_schema` | `Store.workflowy_invocation_facts` (`adoption.py`, `workflowy.py` active invocation/reissue state machine). Wiped at generation exit (`_retire_generation_rows`) and `Host.forget`. |
| **Claude core** | `recoveries` | `(sid, rid PK, body)` (`store.py:315`) | `Supervisor` via `Store.put('recoveries', ...)` | `Supervisor.tick` (via `agenda`), `Host.dispatch('recoveries')`, `Host.__init__` (`:2881` annual expiry backfill), `accounts.known_login_expiry` (`accounts.py:318` direct RO). Deleted by `Host.forget`. |
| **Claude core** | `quota_checks` | `(sid, rid PK, body)` (`store.py:317`; `sid=''`) | `QuotaWake`, `restart_state.stage_episode` / `finalize_service` | `QuotaWake.tick` (via `agenda`), `Host.dispatch('quota_checks')`, `restart_state.read_receipt` (direct RO). Survives `Host.forget`; expired by `expire_control_step` after 90 d. |
| **Claude core** | `observations` | `(sid, rid PK, body)` + partial expression index `observations_by_owner(CASE WHEN json_valid(body) THEN json_extract(body,'$.owner.session') END) WHERE sid=''` (`store.py:319, 1203`) | `ObservationLedger` via `Store.put('observations', ...)` | `Host.dispatch('observations')`, `agenda` (`retirement`), `Host.run_forgets` (deletes by owner `'cc-'+sid` when indexed), `Host._forgotten_observations_slice`. |
| **Claude core** | `observer_recoveries` | `(sid, rid PK, body)` (`store.py:321`; `sid=''`) | `ObserverRecovery` (restart & switch recipes) via `Store.put` | `Host.dispatch('observer_recoveries')`, `restart_state.read_operations*` (direct RO), `agenda` (`observer_publish`, `notice`, `transition`). Expired 7 d after finish by `Store.expire_finished_recovery` (`host.py:3523`, hourly 1-row pass). |
| **Claude core** | `background_task_inputs` | `(sid, generation, tool_use_id PK, task_id, run_id, tool_name, input_raw <=64 KiB, oversize, created_at)` + `background_task_inputs_by_task` (`store.py:323–330`) | `Store.capture_background_inputs` (`store.py:2047`) | `Store.get_background_task_input`, `Host.background_task_input` (Reader-routable). Wiped at generation exit (`_retire_generation_rows`) and `Host.forget`. |
| **Claude core** | `results` | `(sid, identity PK, seq, background, body, parent_tool_use_id, generation)` + `results_by_seq(sid, background, seq)` (`store.py:333–336, 628`) | `NativeSession.project` via `Store`, `Store.migrate` | Duplicate detection & `Store.last_background_result`. Deleted by `Host.forget`. |
| **Claude core** | `stream_ends` | `(sid, generation, stream PK, end)` (`store.py:337–338`) | `Store.append_raw`, `Host.reinstate` | `adoption.build` / channel resume offsets. Deleted by `Host.forget`. |
| **Derived Claude** | `cards` & `catalog_meta` | `cards`: 32 columns + 19 indexes (`catalog/schema.py:17–46`); `catalog_meta(key PK, value)` (`:16`) | `catalog.Cards` (`record_hook`, `touch`/`flush`, `step`) + `Host.settled_stamp` + `catalog.reader_mode` | `catalog.questions`, `catalog.v1`, `catalog.waits`, `Host.account_status`, `Host.resume_forgets`, `Host.walk_at_start`. Droppable derived index; never pruned independently of `sessions`. |
| **Derived Claude** | `agenda` | `(kind, sid, rid PK, due_at)` + `agenda_due(due_at)` (`agenda.py:62–64`) | `agenda.Agenda` (`Store.journal_hook`, `rebuild`, `catch_up`, `cancel`) | `Supervisor.tick`, `QuotaWake`, `ConductorNotices`, `Host.publish_observer_reports`, `ObservationLedger`, `restart_state.read_operations_owed` (direct RO). Droppable derived index. |
| **Neon core** | `agy_sessions` | `(host_uuid PK, execution_id, native_session_id, native_tier_name, role, state CHECK(AGY_EXECUTION_STATES), owner, model, effort, agent, program, socket, parent, run_dir, forgotten, first_launched_at, labels_json, body_json)` + `agy_sessions_by_role`, `agy_sessions_by_startup` (`store.py:1027–1034, 1066–1068`) | `Store.agy_put` / `agy_put_encoded` / `agy_forget_admit` / `agy_forget_finish` | `agy_reads.*`, `Runtime`, `pane` launchRow. Tombstone kept after `forget_neon` (`Host.reinstate_neon` is removed). |
| **Neon core** | `agy_sends` | `(host_uuid, message_uuid PK, generation, accepted_at, status, write_intent, original, submitted NULL, body_sha256, stamp_sender_kind, consumption_step, consumed, completed, body_json)` + `agy_receipts_by_acceptance` (`store.py:1035–1043, 1102`) | `Store.agy_put` / `agy_put_encoded` (via `agy_control.encode`, storing `submitted=NULL` when equal to `original`) | `agy_reads.inputs_page`, `turn_reply_page`, `stored_state`, `receipt`, `adapters/agy_transcript.read_synthetic_steps` (direct RO). Deleted by `run_neon_forget` (`NEON_FORGET_TABLES`) or `expire_control_step` 30 d after session closure. |
| **Neon core** | `agy_sources` | `(host_uuid, generation PK, native_session_id, path, artifact_root, offset, prefix_sha256, tail_sha256, last_step, file_identity, pending, prefix_ok, reconciled, continuity_lost, reason, attached_prior_offset, attached_prior_last_step, last_model_invocation_json, body_json)` (`store.py:1044–1053`) | `Store.agy_put` / `agy_put_encoded`, `Store.agy_order_schema` | `agy_context.native_entries_range`, `latest_model_invocation` (O(1) scalar cache), `agy_reads.card_body`, `adapters/agy_transcript.read_synthetic_steps` (direct RO). Deleted by `run_neon_forget`. |
| **Neon core** | `agy_delivery` | `(host_uuid, result_id PK, generation, native_session_id, step_index, tool_call_id, route, state, completion_cursor, artifact_path, source_bytes, source_sha256, observation_pending, body_json)` (`store.py:1054–1059`) | `Delivery` via `Store.agy_put` / `agy_put_encoded` | `agy_reads.delivery_page`, `Delivery.reconcile`, `Delivery.report` (unpaged decode of all rows per execution). Deleted by `run_neon_forget`. |
| **Neon core** | `agy_live` | `(host_uuid, generation, kind CHECK('control','hook','hook_sha','batch','call'), record_key PK, body_json)` (`store.py:1060–1065`) | `Store.agy_put` / `agy_put_encoded` | Active generation hooks, batches, calls and controls. Wiped on closed-generation `agy_put`, retired by `Host.closure_slice` (`Store.agy_retire`), deleted by `run_neon_forget`. |
| **Neon core** | `agy_events` | `(seq PK AUTOINCREMENT, host_uuid, generation, time, kind, body)` + `agy_events_by_owner(host_uuid, seq)` (`store.py:341–345`; creates `sqlite_sequence`) | `Store.agy_event` (native-hook offset pointers & close_admitted; no ACP-frame/stderr copies) | `reconstruct_pre_upgrade_turn_window`, Neon telemetry (`hooks.bin` offset reads). Deleted by `run_neon_forget` or `expire_control_step` after 30 d. |
| **Derived Neon** | `agy_versions`, `agy_cards`, `agy_backfill`, `agy_meta` | `agy_versions` (4 indexes, `records_version`), `agy_cards(host_uuid PK, version, body)`, `agy_backfill(host_uuid PK, card, ordered, order_epoch, building_epoch, schedule, forgotten)`, `agy_meta(key PK, value)` (`store.py:346–358, 1135`) | `Store.agy_put*` (direct `records_version` accounting; no triggers), `Runtime.store_card` CAS, `Store.agy_order_*`, `Store.agy_forget_*` | `agy_reads.*` (`changes`, `select`, `card`, `resolve`, `closure_bound`), `Runtime.observer_tick` / `apply_frame` CAS. `agy_versions`/`agy_cards` keep tombstones after forget. |
| **Derived Neon** | `agy_event_order` | `(host_uuid, epoch, ord PK, conversation, native_session_id, step_index, generation, offset, end, type, source, status)` + `UNIQUE(host_uuid, epoch, native_session_id, step_index)` (`store.py:360–364, 1148–1152`) | `Store.agy_index_entries`, `Store.agy_order_rebuild`, `Store.agy_order_sweep` | `agy_reads.order_plan` / `order_delta` / `agy_context` metadata lookups. (`turn_reply_page` no longer depends on it — reads `transcript_full.jsonl` via `native_entries_range`.) Deleted on `agy_forget_admit` / `run_neon_forget`. |

### Complete `host.sqlite3` `meta` key inventory (`28dab6a91`)

Every key or key family read or written in `meta(key, value)` (plus `agy_meta` and `catalog_meta`):

| Table | Key | Value shape | Writer(s) (`file:line`) | Reader(s) (`file:line`) | Notes / authority status |
|---|---|---|---|---|---|
| `meta` | `identity` | 32-hex UUID | `store.py:369` (`Store.__init__`) | `store.py:371`, `reader.py:1715`, `agy_reads.py:104`, `restart.py:934` | Stable store identity for cursors and Catalog/Neon answers. |
| `meta` | `receipt_seq` | integer string | `store.py:541` (`phase1_control_schema`), `store.py:575` (`admit_receipt`) | `store.py:537, 574`, `restart.py:936` | Monotonic Claude receipt acceptance counter. |
| `meta` | `store_epoch` | integer string | `syncer.py:592` (`attach` on unclean group crash) | `store.py:836`, `syncer.py:614`, `catalog/cards.py:215`, `restart.py:935`, `claude_rig/run.py:1025` | Forces Catalog token reset (`schema.new_store`) after unclean group crash. |
| `meta` | `sync_mode` | `'inline'` \| `'group'` | `host.py:6005` (`Host.dispatch('sync_switch')`) | `syncer.py:170` (`_stored`), `host.py:6008` | Next-start durability mode (absent defaults to `'inline'`). |
| `meta` | `sync_run` | JSON `{boot_id, ...}` (deleted on clean stop) | `syncer.py:634, 638` (`attach`), `syncer.py:2108` (`Syncer.close`) | `syncer.py:508` (`fence_covered`, direct RO 0 ms timeout), `syncer.py:533` (`reader_fence`), `syncer.py:612` (`attach`) | Detects machine crash under group mode and validates `sync-boundary` fences. |
| `meta` | `agenda_through` | JSON `{table: max_rowid, kinds: [...]}` | `agenda.py:238` (`Agenda.remember`) | `agenda.py:221` (`Agenda.ensure`), `restart_state.py:91` (`read_operations_owed`, direct RO outside host) | Tracks external-writer rowid watermark for derived `agenda`. |
| `meta` | `lifecycle.neon_gate` | JSON `{state, epoch, account, at, decider, reason}` | `antigravity.py:3862` (`_ensure_gate_initialized`, starts `closed`), `antigravity.py:3884` (`_write_gate_locked` via `neon_gate`, `drain`, and auto-close on login mismatch at `:3990, 4012` with forged `collector` decider) | `antigravity.py:3866` (`_get_gate`, used by `admit_generation`, `quota_read`, `neon_gate`, `neon_quiet`, `neon_lifecycle_health`); externally via host `health` IPC by `oc_seat_posture.py:491–506` (`neon_gate_closed`, swallows exceptions) and `oc_neon_switch.py` | **Private mutable start-admission store** beside `engine.sqlite3`; gates every Neon `launch`, `fork`, `resume`, `load`, and `quota_read`. |
| `meta` | `lifecycle.collector_epoch` | JSON `{boot_id, mono}` | **None at `28dab6a91`** (read-only leftover) | `collector.py:237` (`Collector.ensure_epoch`) | Falls back to `self._init_mono` when absent or boot changed. |
| `meta` | `lifecycle.envelope_unreviewed_raised` | JSON list of strings | `store.py:784` (`Store.claim_envelope_unreviewed`) | `store.py:780` | Leftover dedupe key; no live collector loop calls it at `28dab6a91`. |
| `meta` | `native_surface.unknown` | JSON `{"records": {...}, "overflow": {"count": int}}` | `native_register.py:104` (`_load` prune, swallows errors), `native_register.py:119` (`_persist` from `observe`/`flush`, swallows outside txn) | `native_register.py:66` (`_load`), served in `health['native_surface']` (`host.py:5949`) and read externally by `oc_native.py` | Bounded 256-entry register of native items outside `config/native_surface.toml`. |
| `meta` | `login-expiry:<sha256>` | expiry basis string | `supervision.py:587` (`Supervisor.login_expiry`), `host.py:2887` (`Host.__init__` backfill from `recoveries`) | `accounts.py:309–339` (`known_login_expiry`, direct RO SQLite outside host, also scans `recoveries` and swallows errors to `None`), called by `accounts.login_health` and `Host.expiry_peer` | **Private login-expiry cache** read outside the host to classify OAuth/annual accounts as expired. |
| `meta` | `warn_stdio` | JSON list of binary identity hashes | `host.py:4908` (`Host.warn_stdio`, swallows `Exception` at `:4910`) | `host.py:4902` | Dedupe list for one-time `stdio_probe_failed` escalation per binary identity. |
| `meta` | `forget_empty_sid` | JSON `{status: 'started'\|'complete', at}` | `host.py:3121` (`Host.forget(empty_sid=True)`), `host.py:3424` (`Host.run_forgets`) | `host.py:3708` (`Host.resume_forgets`) | Legacy empty-sid forget resume marker (no remaining conversation payload). |
| `meta` | `observations_owner_pass` | JSON `{after, done, removed}` | `host.py:3580` (`Host._forgotten_observations_slice`) | `host.py:3543` | One-time cleanup cursor deleting `observations` belonging to already-forgotten sessions. |
| `meta` | `migration_unit2_scanned` & `migration_unit2` | JSON `{at, moved, seconds}` / `{at, result_copies_moved_from_records, ...}` | `store.py:823, 830` (`Store.migrate`) | `store.py:799`, `catalog/cards.py:259` (`migration_stamp`) | One-time migration completion markers; `migration_unit2` change triggers Catalog restage. |
| `meta` | `working_store_compaction_generation` | integer string | `restart.py:969–970` (`RestartLifecycle.compact_store`) | `restart.py:937` (`_db_stats`) | Monotonic counter bumped before offline `VACUUM`. |
| `agy_meta` | `version`, `derived_version`, `seeded`, `byte_order` | integer / `'1'` strings | `store.py:365–366, 1013, 1195, 1229`, `antigravity.py:5061, 5066` | `agy_reads.py:100`, `store.py:1000, 1164, 1222` | Neon global version head, derivation watermark, and one-time schema migration flags. |
| `catalog_meta` | `store`, `version`, `reader`, `collection_threshold`, `store_epoch`, `clock_anchor`, `lively`, `repaired_through`, `rules_version`, `restage_target`, `restage_through`, `migration_unit2_seen`, `start_settled_stamp` | strings / JSON | `catalog/schema.py:69`, `catalog/cards.py:204–291, 642–671`, `catalog/__init__.py:100`, `host.py:3835–3837` | `catalog/cards.py`, `catalog/questions.py:87`, `catalog/v1.py:92`, `catalog/__init__.py:88`, `host.py:3824` | Catalog token, version, Reader on/off switch, repair/restage watermarks, and `START_SETTLED_STAMP`. |

**Private files beside `host.sqlite3` in `~/.local/state/opencode-companion/`:**
- `claude-headless/host.lock` (process lifetime flock held by `claude_host.py start` -> `serve`, probed by `restart_state.lock_free`).
- `claude-headless/<sid>/owner.lock` & `antigravity/<host_uuid>/owner.lock` (per-session flocks inherited by native children, probed by `restart_state.lock_free` and `antigravity.owner_evidence`).
- `claude-headless/sync-boundary` (128 B double-written binary file published by `Syncer` after WAL sync, read by `syncer.fence_covered` in Reader front).
- `claude-headless/host-start-receipt.json` (private startup phase/witness receipt written by `host_start.write_start_receipt`, read by `restart.py:1134` and `start_after_reboot.sh:92`).
- `claude-headless/call-timings.jsonl` (sidecar appended by `call_timing.CallTimings`, read by `usage_db`).
- `claude-account.json`, `account-selector.lock`, `account-transition.lock` (Claude account selector and transition locks owned by `accounts.py`).

## 2. Commit is not always durable acceptance

```mermaid
flowchart TD
    Write["Host operation or native read"]
    Bytes["Raw files written or channel bytes read<br/>Store.append_raw / sync_raw / agy_raw_append / agy_file_put"]
    Batch["Store.batch<br/>control writes + Catalog record_hook + Agenda journal_hook"]
    Commit["SQLite commit<br/>publish hooks &amp; advance commit_seq"]
    Mode{"meta.sync_mode at start"}
    Full["Inline mode (default)<br/>raw fsync before indexing;<br/>WAL synchronous=FULL"]
    Group["Group mode (Syncer attached)<br/>WAL synchronous=NORMAL, wal_autocheckpoint=0;<br/>_Records coalesces volatile Claude fields (200-250 ms)"]
    Defer{"Deferred batch/scope?<br/>every Neon &amp; maintenance write: yes"}
    Inline["Syncer._sync_hook → _inline<br/>sync owed raw + WAL on core thread;<br/>OSError → _unhealthy (NO silent mode flip)"]
    Round["Syncer thread (_log_round, ≤25 ms idle)<br/>sync raw/created dirs before WAL;<br/>publish 128 B sync-boundary"]
    Barrier["Syncer.durable()<br/>await commit_seq + channel bytes<br/>before external effect or acceptance"]
    Fence["Acceptance fence (unsynced_acceptance)<br/>Core awaits durable();<br/>Reader worker returns reader_fence to Reader front,<br/>held (≤FENCED_MAX=128) until fence_covered releases it"]
    Reply["CLI stdin write, process spawn, or IPC reply"]
    Checkpoint["Syncer._checkpoints thread (PASSIVE, 1000 frames)<br/>+ core _finish_log tail (RESTART_FRAMES=4096)<br/>copies WAL pages; never deletes rows or runs VACUUM"]

    Write --> Bytes --> Batch --> Commit --> Mode
    Mode -->|"inline"| Full --> Reply
    Mode -->|"group"| Group --> Defer
    Defer -->|"no"| Inline --> Reply
    Defer -->|"yes"| Round --> Barrier --> Reply
    Commit -->|"admission read"| Fence --> Reply
    Round -.->|"sync-boundary"| Fence
    Round --> Checkpoint
```

In group mode, `Syncer._unhealthy` (`syncer.py:1987`) fails pending and new durability barriers explicitly without flipping modes or publishing unsynced acceptance (`_fall_back` does not exist). `Syncer.release_session_watches` retires generation channel watches independently of tick health. `Syncer._shm_position` caches one `-shm` descriptor per `(pid, dev, ino)` without closing it under a live SQLite connection (avoiding POSIX lock release).

## 3. Retention, forgets, TTLs and physical reclamation

| Capability | Claude (`cc-`) | Neon (`agy-`) | OpenCode (`ses_`) |
|---|---|---|---|
| Control-table TTL & maintenance (`Host.maintain_working_store`, 20 ms/1 s) | `expire_control_step`: `receipts` 30 d post-close, resolved `escalations` 30 d, `quota_checks` 90 d, terminal/prior-gen `controls`; hourly `expire_finished_recovery` 7 d (`observer_recoveries`); `_forgotten_observations_slice` (`meta.observations_owner_pass`). Generation exit (`_retire_generation_rows`) wipes `workflowy_invocations`, `background_task_inputs`, pending requests & terminal `controls`. Ended `stdout.bin` truncated only after `prior_generations_json` `auth_witness` is synced (`retire_generation_stdout`). | `Host.closure_slice` (64-row deferred windows using `agy_reads.closure_bound`): retires closed-generation `agy_live` (`hook`, `hook_sha`, settled `batch`, answered `control`) and stamps `record.retired`; `expire_control_step`: `agy_sends` 30 d post-close, `agy_events` 30 d. | Separate service `opencode.db`; no host maintenance. |
| Host idle process reaper | **None at `28dab6a91`.** `Collector` is read-only telemetry; `collection.collect_session` (`collection.py:110`) is uncalled. Engine `Close` owns close policy and calls `close_session`. (`Supervisor.consider_quota_close` closes quota-halted sessions via `settle_for_restart(allow_stop=False)` + `close_input`.) | **None at `28dab6a91`.** Engine `Close` calls `antigravity.close`; operator `Runtime.drain` closes settled in-memory sessions. | Service-owned; no host reaper. |
| History-authorized delete (`history_host_prune` / `oc_history.prune`) | Fail-closed checks `Room.active_session_references` + `health.open_escalations`, writes & reads back full original, calls `Host.forget` -> `Host.run_forgets` deletes 8 `FORGET_TABLES` (`receipts`, `controls`, `recoveries`, `results`, `stream_ends`, `workflowy_invocations`, `background_task_inputs`, `escalations`) + `observations` by owner + `remove_forget_files` (run dir, native JSONL, subagent dir). Tombstone stays; `Host.reinstate` can lift it. | Writes & reads back format-2 original (run dir, native files, index snapshot, `agy-meta.json`), calls `Host.forget` -> `Host.forget_neon` (requires `agy_reads.closed_with_proof`) -> `run_neon_forget` deletes 6 `NEON_FORGET_TABLES` (`agy_sends`, `agy_sources`, `agy_delivery`, `agy_live`, `agy_events`, `agy_event_order`) + `remove_neon_files` (`antigravity/<host_uuid>/` ONLY; **`~/.gemini` untouched**). **`Host.reinstate_neon` is removed** (restore is file-only). | Verified full original + native `DELETE` (`oc_history._trim_descendants`). |
| Physical space reclamation | Fresh DB: `auto_vacuum=INCREMENTAL` + idle-gated `Store.reclaim_pages(64)` (`_reclaim_working_store_step`, deferred); WAL truncated after `PASSIVE` checkpoint + `journal_size_limit=64 MiB`. Legacy DB conversion / offline `VACUUM`: guarded `claude_restart --compact-store` (`RestartLifecycle.compact_store`, invalid with `--warm`, bumps `meta.working_store_compaction_generation`). | **Shares the same `host.sqlite3` file** and `reclaim_pages` / `--compact-store` `VACUUM` (**caveat:** `RestartLifecycle.native_absence()` checks Claude owners and `host.lock` only, not live Neon ACP processes). | Separate DB; untouched by host compaction. |

## Source owners

- `store.py`: `Store`, `phase1_control_schema`, `phase2_columns`, `admit_receipt`, `workflowy_invocation_put`, `inputs`, `capture_background_inputs`, `get_background_task_input`, `batch`, `put`, `forget_batch`, `agy_control_schema`, `agy_order_schema`, `agy_put`, `agy_put_encoded`, `agy_index_entries`, `agy_order_rebuild`, `agy_order_sweep`, `agy_forget_admit`, `agy_forget_finish`, `agy_raw_append`, `agy_records`, `agy_event`, `append_bytes`, `append_raw`, `raw`, `raw_frames`, `expire_finished_recovery`, `expire_control_step`, `reclaim_pages`, `meta_get`/`meta_set`/`meta_put`.
- `syncer.py`: `attach`, `_Records`, `Syncer`, `_created_hook`, `_sync_hook`, `_inline`, `durable`, `_tick`, `release_session_watches`, `_unhealthy`, `_log_round`, `_checkpoints`, `_shm_position`, `reader_fence`, `fence_covered`.
- `auth_witness.py`: `generation_auth_witness`, `retained_generation_initialization`, `ensure_generation_auth_witness`; `agy_control.py`: `encode`, `decode`; `host_enums.py`: control vocabularies & `AgyEncodedPut`.
- `host.py`: `NativeSession.persist_generation_auth`, `Host.forget`, `Host.forget_neon`, `Host.reinstate`, `Host.run_forgets`, `Host.run_neon_forget`, `Host.maintain_working_store`, `Host.maintain_once_slices`, `Host.closure_slice`, `Host.retire_generation_stdout`, `Host.background_task_input`.
- `restart.py`: `RestartLifecycle.compact_store`; `catalog/schema.py` & `catalog/cards.py`; `agenda.py`; `native_register.py`; `accounts.py`: `known_login_expiry`; `scripts/history_host_prune.py`: `prune_host`, `run_after_capture`.
