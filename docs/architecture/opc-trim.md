# History, the permanent archive, trimming and restore

**Beacon tags:** `opc-history`, `opc-trim`, and `opc-stores`.
**Code pin:** `28dab6a910b22852c71fc774cf05a14f3e9d78cb` (current-state "before" picture; describes what the code actually does today, including private stores, heuristics, scans, polls, lock boundaries, swallowed errors and retired/unimplemented routes).
**Neighbours:** [opc-host-store.md](opc-host-store.md) (host tables, forgets and compaction), [opc-neon-host.md](opc-neon-host.md) (Neon host execution and `forget_neon`), [opc-archive.md](opc-archive.md) (Workflowy archiving and daily schedule), [opc-delete-guard.md](opc-delete-guard.md) (agent shell delete guard). `docs/architecture/opc-rows.md` is retired and absent at `28dab6a91`.

**Primary code owners:**
- `scripts/oc_history.py`: permanent archive SQLite schema (`archive.sqlite3`), three-runtime reducers, 15-minute `capture`, daily `sweep`, monthly/yearly `export_archive`, `verified` gate, `read_original`, `rebuild`, `seed_missing`, `backfill_seals` / `refresh_seals`, `RememberedHostRows`, `Sources`, `Telemetry`, `junk`, and `oc.sh history` CLI dispatch.
- `scripts/history_trim.py`: public four-function trim/restore interface (`run`, `plan`, `trim_one`, `restore`), shared R1–R7 policy, `_write_originals`, and three private adapters (`ClaudeTrim`, `OpenCodeTrim`, `NeonTrim`).
- `scripts/history_host_prune.py`: 15-minute post-capture and CLI (`oc.sh history host-prune`) host-retention pass (`prune_host`, `run_after_capture`) for closed Claude and Neon sessions.
- `scripts/oc_history_settings.py`: flat config loader (`config/session-history.json`, overridable by `OC_SESSION_HISTORY_CONFIG`; at `28dab6a91`, `trim_enabled: true`).
- `scripts/history_capture_units.py`: systemd installer for `oc-history-capture.{service,timer}`, `oc-history-sweep.{service,timer}` and `oc-census.{service,timer}`.
- Seal & App seams under `opc-history`: `scripts/oc_seal_ledger.py` (over `engine.sqlite3.prog_records`), `scripts/oc_seal_status.py`, `scripts/oc_seal.py`, `scripts/oc_dev_artifacts.py`, `scripts/oc_pins.py` (over `MarkStore`), `transcription-pane/history_archive.py` (`GET /api/history/*`), `transcription-pane/seal_queue.py` (`SealScan`), `transcription-pane/universe.py`, `scripts/engine/meta/feeds.py` (`LibraryHistory`).

## 1. History capture, archive, seals, readers and 15-minute host prune

```mermaid
flowchart TD
    CapTimer["oc-history-capture.timer<br/>*:10/15 system unit<br/>oc.sh history capture"]
    SweepTimer["oc-history-sweep.timer<br/>daily system unit<br/>oc.sh history sweep"]
    SealChild["oc_seal.run_seal<br/>detached child: history archive --program CORE<br/>(spawn error swallowed into warning)"]
    CapLock["history_capture_lock<br/>EX history-capture.lock + SH history-run.lock<br/>non-blocking: HistoryBusy skips exit 0"]
    MaintLock["history_lock (reentrant in thread)<br/>EX history-maintenance.lock + SH history-run.lock<br/>waits up to 900 s"]
    Capture["oc_history.capture<br/>archive(Selection()) -> open + closed convs<br/>1 h capture_incomplete torn-line heuristic<br/>404 / missing path -> gone"]
    HostPrune["history_host_prune.run_after_capture<br/>runs after capture lock release when trim_enabled<br/>lock_wait=0, cap 50 sessions / 120 s, require_export=False<br/>skips HistoryBusy / tripwire; catches all Exception"]
    Sweep["oc_history.sweep<br/>archive(idle=24 h) -> finish_archive_run<br/>-> history_trim.run(automatic=True)<br/>-> one-time _send_keep_plan via Mail<br/>-> _write_trim_status(trim-status.json)"]
    Sources["oc_history.Sources (read-only)<br/>Claude: ~/.claude/projects/*/*.jsonl + subagents + Host IPC / RememberedHostRows<br/>OpenCode: HTTP GET /api/session* + Meta RunningOwners<br/>Neon: antigravity.changes (50-page budget -> neon_inventory) + agy_transcript"]
    Write["write_session (per-key history-sessions/*.lock, wait=0)<br/>v3 sessions + zlib bodies + V4 session_turns + optional facts + units<br/>reads Room.marks(kind='name'); busy key deferred"]
    ArchiveDB[("archive.sqlite3 (WAL, schema v3 / V4)<br/>meta (21 keys), neon_inventory, sessions,<br/>bodies, units, facts, session_turns")]
    Exports["export_archive -> ManagerLibrary/history/<br/>session-history-YYYY-MM.jsonl.gz (atomic replace)<br/>carries never-seen rows from old image; seed_missing rebuilds"]
    Seals["oc_seal_ledger (engine.sqlite3 prog_records)<br/>backfill_seals (Workflowy YAML) + refresh_seals<br/>(copies sealed_at/seal into archive.sqlite3.units)"]
    Readers["Read-only readers of archive.sqlite3<br/>HistoryArchive (GET /api/history/*, mode=ro)<br/>LibraryHistory -> Room.program_reach / Meta._history_facts<br/>oc_claude_view.conversation / oc_search / oc_view_find / oc_uncaptured<br/>oc_seal_status.session_star_counts (SessionPins x archive sessions)"]

    CapTimer --> CapLock --> Capture --> Sources --> Write --> ArchiveDB
    CapLock -. "lock released, if trim_enabled" .-> HostPrune
    SweepTimer --> MaintLock --> Sweep --> Sources
    Sweep --> Seals --> ArchiveDB
    Sweep --> Exports
    SealChild --> Sources
    ArchiveDB --> Exports
    ArchiveDB --> Readers
```

**Schema & migration (`scripts/oc_history.py`):** `archive.sqlite3` runs at `SCHEMA_VERSION = 3`, `ARCHIVE_VERSION = 4`: closed lowercase `sessions.role` (`ARCHIVE_ROLES` + `ROLE_ALIASES`), decomposed `(backend, native_uuid, is_subagent, agent_id)`, typed `(manager_ordinal, manager_sub_ordinal)`, optional compact telemetry `facts` (`usage_db_turns`, reading `host.sqlite3` receipts directly read-only for Claude), and persisted offset-addressed `session_turns(author_kind, segments_json)` via `memory.l1_history.classify_turn`. `open_archive(readonly=False)` runs the metadata-only v2→v3 migration (`oc.sh history migrate`); `readonly=True` raises `ArchiveMigrationRequired` on v2. `seed_missing()` rebuilds an absent `archive.sqlite3` from `session-history-*.jsonl.gz` via `rebuild(replace=False)` before any writer opens it.

**Who decides capture and seal-status refusals:**
- `oc_history.main`: refuses `capture` only on hard source/DB failures (`HistoryBusy` prints skipped and exits `0`); refuses `sweep` on `tripwire_halt()` (fail-open if `oc_tripwire` raises) or `HistoryBusy` (exit `1`).
- `write_session` (`oc_history.py:1863`): refuses live writes on unknown role or unparseable session/manager IDs (`_prepare_session_row`); silently returns `False` (no write) if `pruned_at IS NOT NULL`, transcript-to-record downgrade, older overlapping witness (`_older_capture`), or identical witness at V4; defers busy per-session lock (`HistoryBusy`).
- `oc_seal_status.unsealed` (`oc_seal_status.py:554`) and `transcription-pane/seal_queue.py` (`SealScan`): discover unsealed programs through paginated `Room.programs(index_only=True)` (failing closed on unreadable Room), cache depth-0 Workflowy root reads in `~/.local/state/opencode-companion/pane/seal-roots.json` keyed by `--changed-since` Room versions (falling back to full scan on cache/MARK error), read pause via `_typed_pause_probe` (`Store.reader` + `ProgRecords.pause`, fail-closed) + `Room.program`, and compute `session_stars` via `session_star_counts()` joining `SessionPins` against `archive.sqlite3.sessions`.

## 2. The trim, host-prune and restore paths

```mermaid
flowchart TD
    Daily["oc_history.sweep<br/>trim_enabled=true & no tripwire halt<br/>(holds history-maintenance.lock)"]
    CLI["CLI doors<br/>oc.sh history prune [--dry-run] [--key K [--now]]<br/>oc.sh sessions --prune -> oc_sessions.run_prune"]
    HostDoor["15-min post-capture / CLI<br/>oc.sh history host-prune / run_after_capture<br/>(history_host_prune.prune_host)"]
    RestoreDoor["oc.sh history restore KEY<br/>history_trim.restore<br/>(NO History lock acquired)"]
    Plan["history_trim.plan (R1-R7)<br/>Room.marks(star,keep) + Room.active_session_references<br/>+ Host.health(open_escalations) + oc_seal_ledger.read<br/>+ _freestanding_keeps + _relay_named<br/>+ Workflowy _trim_program_notes / _program_trim_state<br/>-> writes prune-plan-STAMP.json"]
    HostPlan["history_host_prune.prune_host<br/>4 buckets: neon_closed (30 m), claude_orphan_missing_raw,<br/>claude_sealed_plain (30 m), claude_free_worker (60 m)<br/>Room.programs #oc-persist regex + Room active refs + escalations"]
    Adapters["Private adapters in history_trim.py<br/>ClaudeTrim · OpenCodeTrim · NeonTrim"]
    KeyLock["Per-closure history_session_locks<br/>replan / recheck inside lock<br/>_write_originals -> tar.gz + SHA-256 read-back"]
    Gate["oc_history.verified<br/>history_trim.run: require_export=True<br/>history_host_prune: require_export=False"]
    Effect["adapter.forget<br/>Claude: Host.forget (decider)<br/>OpenCode: _moved_since_verified (swallows errors) -> HTTP DELETE<br/>Neon: Host.forget -> Host.forget_neon (rows + run folder only)"]
    Observe["adapter.observe -> _mark_pruned<br/>(--key polls 0.2 s up to 90 s; sweep checks once)<br/>then export_archive + pack_finished bookkeeping"]
    Unnamed["NeonTrim.unnamed (in automatic run)<br/>gated on 'forget_native' in antigravity_operations<br/>INERT at 28dab6a91 (host unimplemented; vocab module missing)"]
    RestDispatch["adapter.restore (no History lock)"]
    RestClaude["ClaudeTrim._restore_claude<br/>no-replace file links (prefix match on jsonl)<br/>-> Host.reinstate -> state verify -> _mark_restored + export"]
    RestOC["OpenCodeTrim._restore_opencode<br/>missing ancestors (404) first -> oc_import_session<br/>-> JSON/settled-message compare -> _mark_restored + export"]
    RestNeonExec["NeonTrim._restore_antigravity (execution format 2)<br/>check card != forget-pending -> no-replace run/ + native/ files ONLY<br/>NEVER reinstates host rows; returns [] (pruned_at NOT cleared)"]
    RestNeonNat["NeonTrim._restore_managed (antigravity-native:)<br/>calls antigravity.restore_native (begin/stage/commit)<br/>UNIMPLEMENTED on host & missing agy_native_vocab at 28dab6a91"]

    Daily --> Plan
    CLI --> Plan
    Plan --> Adapters --> KeyLock --> Gate --> Effect --> Observe
    HostDoor --> HostPlan --> Adapters
    HostPlan --> KeyLock
    Observe -. "automatic=True" .-> Unnamed
    RestoreDoor --> RestDispatch
    RestDispatch --> RestClaude
    RestDispatch --> RestOC
    RestDispatch --> RestNeonExec
    RestDispatch --> RestNeonNat
```

**Who decides each trim/restore refusal:**
- **R1–R7 planner (`history_trim.plan`):** refuses/holds on any unreadable `Room.marks` (raises `MarkMigrationPendingError`), unreadable `Room.active_session_references()` or non-`ok` store coverage, absent/malformed `Host.health` `open_escalations`/`open_escalation_sessions`, unreadable `_freestanding_keeps()` (Managers, watch, inbox/allocator agents, parked seat bases, live doorbells), unreadable `_relay_named()`, unreadable Workflowy root/seal/`ConductorState`/socket, `#oc-persist` title match, active `Keep`/star marks, `restored_at` under `automatic=True`, age/grace/holiday-wake floors, live/non-ended runtime state, or failed `oc_history.verified()`. `--key --now` removes age holds only.
- **15-minute host pruner (`history_host_prune.prune_host`):** refuses whole run on `tripwire_halt()`, unreadable `Room.marks`, `_persisted_programs()`, `_freestanding_keeps()`, `_relay_named()`, `Host.health` escalations, or `Room.active_session_references()`; skips individual sessions on `HistoryBusy` (`lock_wait_seconds=0`), failed `verified(..., require_export=False)`, changed host live/ended state, active refs/escalations inside the per-session lock, or `OriginalChanged`. Never touches OpenCode or unsealed intact Claude sessions.
- **Effect-time host & native owners:** Claude `Host.forget` and Neon `Host.forget_neon` own host-side tombstoning and async file deletion; OpenCode `Session.remove` (`DELETE /api/session/<id>`) deletes unconditionally with no server-side witness check; `ClaudeTrim._restore_claude` refuses on `forget_pending`, target byte conflict, or missing `reinstate` capability; `NeonTrim._restore_antigravity` refuses on `forget_pending` or target byte conflict; `OpenCodeTrim._restore_opencode` refuses on HTTP import errors (other than 409) or `info`/settled-message conflicts.

## 3. What each runtime reads, removes and restores at `28dab6a91`

| | Claude Code | OpenCode | Neon (`antigravity`) |
|---|---|---|---|
| **Inventory** | `Sources.host_list` (`session` / paged `inventory` / `RememberedHostRows` `changes` cache) + disk glob `subagents/agent-*.jsonl` + fallback `Sources.transcripts()` scan | HTTP `GET /api/session` + `GET /api/session/status` + `programs_for_opencode` (`engine.meta.rules.RunningOwners`) | `antigravity.select` (`execution_id`/`program`) or `Sources.antigravity_list` (`antigravity.changes` into `archive.sqlite3.neon_inventory`, max 50 pages/run shared by archive and trim) |
| **Ended proof** | `owner_proved_gone(record)` and not `seat_busy(record)` | `status.get(id, 'idle') == 'idle'` (absent status treated as idle) | Current `card/1` (not `writer.behind`/`stalled`), `process.state == 'absent'`, `process.absence_proved is True`, `close.state != 'closing'` |
| **Full original (`_write_originals`)** | Format 1: main + subagent transcripts, `<stem>/` folder, host run folder, `host-record.json` | Format 1: `session.json` (read before messages) and `messages.json` | Format 2 (`_neon_original_members`): `run/<host_uuid>/**`, `native/{conversations,brain,annotations}/...`, `native-index.json` (RO SQLite read of `conversation_summaries.db` + `cache/conversation_metadata.json`), `agy-meta.json` (from `antigravity.state`, else `card`, else archived `source_json`). **No `export_original` call and no `agy-records.json`/`agy-events.json`/`agy-cut.json`** (only read-only decode of pre-existing format-1 files remains in `read_original`) |
| **Removal (`adapter.forget`)** | `Host.forget(execution_ids=[id], decider=...)` (both daily `history_trim.run` and 15-min `history_host_prune`) | `_moved_since_verified` `time.updated` re-read (swallows read exceptions and still deletes), then unconditional HTTP `DELETE` (`oc_sessions._delete`); never in `history_host_prune` | `Host.forget` → `Host.forget_neon` removes host DB rows + run folder only (`~/.gemini/antigravity-cli/` untouched; both daily `history_trim.run` and 15-min `history_host_prune`). Native `witness` payload is attached only if `forget_native` is advertised (not advertised at `28dab6a91`) |
| **Completion (`adapter.observe`)** | `Host.state` shows `archived` and not `forget_pending` | Returns `True` immediately after HTTP `DELETE` | `antigravity.card` (else `state`) shows `forgotten` without `pending` |
| **Restore (`history_trim.restore`, no History lock)** | `_restore_claude`: no-replace file links (jsonl prefix-growth counts as `equal`), then `Host.reinstate` (lifts tombstone or inserts record, seeds `stream_ends`), `Host.state` verify, then `_mark_restored` + `export_archive` | `_restore_opencode`: walks missing ancestors via HTTP 404, imports parent-first (`oc_import_session`), compares `info` + settled messages, then `_mark_restored` + `export_archive` | **Execution original (`_restore_antigravity`, `history_trim.py:1226-1278`):** checks card not `forget-pending`, restores `run/` and `native/` files on disk by no-replace links, skips metadata/index/legacy members, **never reinstates host rows** (`Host.reinstate_neon` removed), reports `readable, not resumable`, and **returns `[]`** (`pruned_at` is NOT cleared and `restored_at` is NOT set) |
| **Native-only lane (`antigravity-native:`)** | Not applicable | Not applicable | **Inert / non-runnable at `28dab6a91`:** `NeonTrim.unnamed`, `trim_one('antigravity-native:...')`, and `_restore_managed` (`antigravity.restore_native` begin → staged `antigravity-restoring/<id>/` → commit) depend on unimplemented host ops (`forget_native`, `restore_native`) and missing module `claude_headless.agy_native_vocab` |

## 4. Stores, lock files and `archive.sqlite3` `meta` keys at `28dab6a91`

| Store / file | Writer(s) | Reader(s) | Notes |
|---|---|---|---|
| `~/.local/state/opencode-companion/history/archive.sqlite3` (WAL; 7 tables: `meta`, `neon_inventory`, `sessions`, `bodies`, `units`, `facts`, `session_turns`) | `oc_history.py` (`open_archive`, `write_session`, `archive`, `capture`, `sweep`, `export_archive`, `backfill_facts`, `backfill_turns`, `backfill_seals`, `refresh_seals`, `rebuild`), `history_trim.py` (`_mark_pruned`, `_mark_restored`, `NeonTrim`), `history_host_prune.py` (`_observe_and_mark`) | `HistoryArchive` (`GET /api/history/*`), `LibraryHistory` (`Room.program_reach`, `Meta._history_facts`), `oc_claude_view.conversation`, `oc_search`, `oc_view_find`, `oc_uncaptured`, `oc_seal_status.session_star_counts`, `oc_seal.seal_root_missing`, `oc_seat.trimmed_refusal`, `usage_db_turns` | `units.{sealed_at,seal}` is a refreshed copy of `oc_seal_ledger` (`refresh_seals`). `neon_inventory` is a local cache of host `antigravity.changes` cards. |
| `~/.local/state/opencode-companion/history/host-rows.sqlite3` (`RememberedHostRows`: `remembered`, `host_rows`) | `oc_history.RememberedHostRows._replace` (CAS on `store`, `version`, `REMEMBERED_SHAPE`) | `Sources.host_list(all=True)` (`history_trim.plan`, `history_host_prune._claude_inventory`) | Derived droppable cache of Claude host trim rows (`TRIM_RECORD_KEYS` + `TRIM_LABEL_KEYS`); resets on token/version/shape change. |
| `~/.local/state/opencode-companion/history/prune-plan-<stamp>.json` | `history_trim._write_plan` | Operator / `sweep_summary` (`plan_path`) | When `trim_enabled`, `_write_plan` prunes older `TRIM_PLAN_RE` files past `trim_plans_keep` (default `3`), independent of `retention_rules_enabled`. |
| `~/.local/state/opencode-companion/history/trim-status.json` | `oc_history._write_trim_status` (atomic replace at end/error of `sweep` and tripwire skip) | `oc_census` (S1 health record) | Private status receipt beside `archive.sqlite3`. |
| `~/.local/state/opencode-companion/history/history-operations.log` | `oc_history.history_log` (`prune`, `host-prune`, `restore`, `backfill_seals`, `seed_missing`, plan-retention errors) | Operator / audit | Unrotated permanent receipt log, separate from `DiagnosticLog`-rotated `history.log`. |
| `ManagerLibrary/history/session-history-YYYY-MM.jsonl.gz` & `full-originals/YYYY-MM/*.tar.gz` | `oc_history.export_archive` (images); `history_trim._write_originals` & `_native_original` (originals) | `oc_history.ExportIndex`, `rebuild`, `seed_missing`, `read_original`, `oc_claude_view`, `backfill_facts`, `history_trim.restore` | `export_archive` carries `never_seen` rows verbatim from the replaced image; `_clean_original_temps` unlinks `*/.*.tmp` older than 24 h during `sweep`. |
| WSL flocks in `lock_dir` (`~/.local/state/opencode-companion/transcription-pane/`): `history-maintenance.lock`, `history-capture.lock`, `history-run.lock`, `history-sessions/<sha256>.lock` | `oc_history._history_file_lock` (`history_lock`, `history_capture_lock`, `history_session_locks`) | Same (exclusive holders write `{verb,pid,since}` JSON inside lock file; busy reader `pread`s it) | Kernel flocks serialize History writers only; never exclude native Claude/OpenCode/Neon writers or Room/MarkStore writers. Per-key lock files are never unlinked. |
| `~/.local/state/opencode-companion/pane/seal-roots.json` | `oc_seal_status.unsealed` (via `oc.sh seal --unsealed --root-cache`) | `oc_seal_status.unsealed` (invoked by `transcription-pane/seal_queue.py` `SealScan` every 30 min; full scan every 24 h) | Version-keyed Workflowy root read cache (`{core: {version, root, read_at}}`) paired with base64 `--changed-since` MARK. |

**Complete `archive.sqlite3` `meta` key inventory (`28dab6a91`, 21 keys):**
- Schema/version: `schema_version`, `archive_version`, `created_at` (`oc_history.open_archive`, `_migrate_archive`).
- Capture & sweep receipts: `last_capture_at`, `last_capture`, `capture_incomplete` (`oc_history.capture`, `status`); `last_sweep_at`, `last_sweep`, `last_trim_at`, `last_trim` (`oc_history.sweep`, `status`, `HistoryArchive.programs` reads `last_sweep_at`).
- Export & seal tracking: `export_periods`, `export_stale_periods`, `last_export_at` (`oc_history._remember_export_periods`, `export_archive`, `backfill_facts`, `backfill_turns`, `rebuild`); `seals_backfilled_at` (`oc_history.backfill_seals`, `finish_archive_run`, `status`).
- Keep-plan transition state: `keep_rule_since` (`oc_history.sweep` sets once when `trim_enabled`, read by `history_trim.plan` for 7-day floor); `keep_rule_card_at`, `keep_rule_card_attempt_seq`, `keep_rule_card_mail_id` (`oc_history.sweep` + `_send_keep_plan` Mail delivery reconciliation).
- Neon cursors: `neon_inventory_cursor` (`Sources.antigravity_list`, `{store, version}` JSON); `neon_unnamed_cursor`, `neon_native_pending` (`NeonTrim._directory_page`, `_trim_native_one`, `unnamed` — inert while `forget_native` is unadvertised).

## 5. Honest ledger of heuristics, scans, polls, swallows and retired routes (`28dab6a91`)

- **Heuristics, clocks and text/path scans:**
  - **Torn-line 1-hour timer (`oc_history.capture:2909-2945`):** `IncompleteTranscript` skips once and fails only when `(ino, size, mtime_ns)` is unchanged on the next capture or elapsed time reaches `CAPTURE_TORN_LIMIT_MS` (1 hour); OpenCode HTTP 404 or missing Claude transcript path converts capture failure to `gone`.
  - **Sweep idle filter (`oc_history.sweep:2616`):** `Selection(idle=settings.sweep_idle_hours)` (24 h) filters which changed conversations the daily sweep archives (`capture` uses `Selection()` with no idle cutoff).
  - **Claude path/meta geometry & clock fallback (`oc_history.py:1219-1247, 1959-1965, 2185-2204`):** `Sources.transcripts()` globs `~/.claude/projects/*/*.jsonl` and `*/subagents/agent-*.jsonl`, derives subagent parent/child keys from directory layout and reads `.meta.json` for `description`/`agentType`; `session_times()` falls back to file `st_mtime_ns` when both record and host clocks are absent.
  - **Trim age, holiday-wake and Workflowy prose/title scans (`history_trim.py:54-87, 1442-1619, 1769-2098`):** 7-day sealed/freestanding/program-idle cutoffs, 7-day `keep_rule_since` floor, `_program_newest` holiday-wake window, `#oc-persist` title regex (`PERSIST_RE`), `ConductorState` child-title regex fallback (`STATE_TITLE`), regex scraping of root note and `ConductorState` prose for session IDs (`_NAMED_CC`/`_NAMED_AGY`/`_NAMED_UUID`/`_NAMED_SES`) and `[ap:CORE]` handles, and socket `read_landing` scans for `## PARTIAL`.
  - **15-minute host-prune heuristics (`history_host_prune.py:26-75, 369-427`):** minute-based grace floors (30 m Neon / 30 m sealed Claude / 60 m free Claude workers), filesystem probe `_claude_raw_missing` (`stdout.bin`/`prompt.md`), `Room.programs` title `PERSIST_RE` scan, and `verified(..., require_export=False)` (skips monthly backup check).
  - **Seal/star/dev-artifact side paths:** `oc_seal_status.session_star_counts` (`:466-490`) computes program session-star counts from `SessionPins` joined against History's `archive.sqlite3.sessions` copy; `oc_dev_artifacts.py` deletes clean worktrees and standalone clones at seal from Workflowy `Development artifacts` table fields (including calendar dates) plus live CWD/Project-Map scans (`clone_evidence`); `oc_history.backfill_seals` falls back to last activity time when Workflowy creation time is absent.
  - **Direct RO reads of `host.sqlite3` outside the host:** `agy_transcript.read_synthetic_steps` (called by `reduce_antigravity`) and `usage_db_turns.host_receipts` (called by `compact_facts`) open `host.sqlite3` directly read-only.
- **Polling & lock gaps:**
  - `history_trim.restore()` (`history_trim.py:2323-2383`) acquires **no History lock** (`history_lock` or `history_session_locks`) while restoring files, calling `Host.reinstate`/`oc_import_session`, updating `archive.sqlite3` and running `export_archive`.
  - `history_trim.run` / `trim_one` poll `observe()` every `0.2 s` up to `90 s` for `--key` (one check for sweep); `prune_host(wait=True)` polls `Host.health['forget']` every `0.5 s`; `oc_history.junk()` polls `Host.health['forget']` every `0.5 s` until terminal.
  - `OpenCodeTrim._moved_since_verified` (`history_trim.py:660-678`) narrows but cannot close the race before unconditional OpenCode `DELETE`, and catches `Exception` to proceed with deletion when the re-read fails.
- **Swallowed errors & fail-open seams:**
  - `tripwire_halt()` (`oc_history.py:2584-2590`) swallows all `Exception` and returns `None` (fail-open).
  - `run_after_capture()` (`history_host_prune.py:592-621`) swallows `HistoryBusy` and all `Exception` so 15-minute capture does not fail.
  - `OpenCodeTrim._moved_since_verified` (`history_trim.py:674-675`) swallows read exceptions; `oc_history.verified` (`:3306-3309`) maps OpenCode 404 to `source-gone` and any other `Exception` to `witness-changed`.
  - `compact_facts` (`oc_history.py:1546`), `Telemetry._read` (`:1501`), `_write_plan` retention cleanup (`history_trim.py:2191-2202`), `export_archive.never_seen` (`oc_history.py:3036`), `oc_seal_status.session_star_counts` (`:473, 488`), `oc_seal_status.parse_root` (`Room.policy` catch, `:136`), `oc_seal_status.unsealed` (`root_cache`/`MARK` catch, `:597`), `oc_seal.run_seal` archive-child spawn (`:1280`), and `oc_seal.seal_root_missing` (`:1337`) all swallow errors into degraded/empty/fallback answers.
- **Retired & unimplemented routes:**
  - **Retired/deleted:** `Host.export_original`, `Host.reinstate_neon`, `transcription-pane/history_sweep.py` (`HistorySweep`), `rows.sqlite3` / `opc-rows` (`docs/architecture/opc-rows.md`), legacy `program-seals.jsonl` file (`oc_marks.cutover` skips seals), and desktop V1 `sessions.js` History switcher (`useSource`/`historyPage`/`openArchived`; V1 `GET /api/history/*` server routes in `transcription-pane/history_archive.py` remain live).
  - **Unimplemented at `28dab6a91`:** Host `antigravity` operations `forget_native` and `restore_native` do not exist in `scripts/claude_headless/`, and `claude_headless.agy_native_vocab` imported by `NeonTrim` (`history_trim.py:700, 832, 861, 905, 1059`) does not exist in the repository. `NeonTrim.unnamed` (500-name directory scan, 30-day mtime check, `/proc/sys/kernel/random/boot_id` aside-folder compare), `trim_one('antigravity-native:...')`, `NeonTrim._restore_managed`, and `NeonTrim.forget`'s native witness attachment are all inactive at `28dab6a91`.
