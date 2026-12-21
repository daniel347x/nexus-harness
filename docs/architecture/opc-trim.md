# History, the permanent archive, F2 purge state machine, and restore

**Beacon tags:** `opc-history`, `opc-trim`, `opc-stores`.
**Related diagrams:** [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [host persistence](opc-host-store.md) (`opc-host-store`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [Workflowy archiving](opc-archive.md) (`opc-archive`), [delete guard](opc-delete-guard.md) (`opc-delete-guard`).
**Status:** Replaced whole on `d2/followup-decoder-r2-build` (from `origin/main` `0666d02d1`, tree `bd5e43ef88a37616ae03d97631fa790bcdcc0798`) preserving `[ap:AOSNVP]` Items 1A–1D, Level 1 Tower F2 locking ground-truth correction at `0ce9a172c`, and `[ap:82ZNOZ]` rev 2 / `[ap:VTKLWH]` `c0eb27854`, and applying `[ap:1QSDVF]` revision 2 (cleared by veto `[ap:361JUC]` and Tower `[ap:SX1HW2]`: single-owner local `GENERIC/MODEL` interval closure in `agy_records.py`, required `committed_end`/`incomplete_tail` and physical-offset witnesses in `oc_history.py::reduce_antigravity`, `IncompleteTranscript` deferral on live/dry-run capture in `capture_neon`/`_archive_body`, and strict final purge protection).

## 1. F2 purge state machine, actual OS locks, and transaction seams (`§3.9`)

```mermaid
flowchart TD
    C0["close_requested_at (terminal close, seal, handoff, sweep purge_sweep of an everyday park,<br/>explicit purge's I-3 close) in one (state, purge) tx via core X6; park never writes it"] --> P0["purges: pending"]
    X12["load / fork pre-effect tx via core X12<br/>refuses deleting; writes purge_uses: active"] -. "fact 8 holds until ended or reboot" .-> PL
    P0 --> PL{"step 3 planning predicate (rowed only)<br/>facts 1-5, fact 7 store half, fact 8<br/>selects pending & withdrawn;<br/>skips plan_returned, deleting & same-run withdrawals"}
    PL -- "P empty" --> NO["no Mail notice sent<br/>(held pairs returned in result['held'] only)"]
    PL -- "P non-empty" --> PN["ONE (purge, state) tx: planned (plan_count + 1)<br/>+ Mail.send purge-plan:&lt;hash&gt; to role:inbox<br/>(complete P; held display &lt; 4 KiB via &lt;=25 inline or &gt;25<br/>committed engine + reason-code groups + --list footer;<br/>stored purges.why &amp; public result['held'] unclipped)"]
    PN --> N2{"step 2 (later run, rowed):<br/>plan_notice_key state?"}
    N2 -- "waiting / passing / not known" --> PN
    N2 -- "returned" --> PR["plan_returned (sticky; no auto re-plan)<br/>explicit --replan -> pending | --apply"]
    N2 -- "passed" --> EN{"engine?<br/>(carried / unobserved-drain / null-run_scope<br/>Claude or Neon requires later boot_id)"}
    FO["explicit oc.sh history purge --key --apply on foreign:*<br/>OpenCode: live HTTP API<br/>Claude & Neon: plain delete (Dan [ap:HAOAN5])"] --> EN
    EX["explicit oc.sh history purge --key --apply (rowed)"] --> EN

    EN -- "Claude & OpenCode<br/>(rowed & foreign:opencode:*)" --> AR["global history_lock (no per-key history_session_locks on purge)<br/>Claude rowed paths: recorded / --path / pre-C7 boot_id IS NULL carried only<br/>publish .tar.gz + fsync + SHA-256 readback<br/>check live in-use across target & siblings"]
    EN -- "Antigravity / Neon<br/>(purge-only; no .tar.gz, no restore)" --> NG["actual Neon purge locks: global history_lock -> _neon_ofd_locks (F_OFD_SETLK on closure *.db)<br/>calls capture_neon(under_purge_lock=True, _session_locked=True, allow_incomplete=False) -> short archive.sqlite3 tx<br/>[no per-key history_session_locks on purge; write_session takes per-key lock only when _session_locked=False;<br/>ordinary capture/archive uses global history_lock -> per-key history_session_locks, ZERO F_OFD_SETLK]<br/>reduce_antigravity requires committed_end &amp; incomplete_tail, physical-offset witness sort, raw_bytes = committed_end;<br/>final purge keeps strict allow_incomplete=False so incomplete parallel EOF holds capture_decode_failed:step_order_invalid;<br/>Room.purge sole purge-state gate; write_session raises ArchiveWriteRefused on older_capture,<br/>ignores legacy pruned_at &amp; advances archived_at past old pruned_at;<br/>all 7 NeonCaptureError catch sites preserve code:detail into PurgeHold;<br/>records history_captures in separate short engine.sqlite3 tx;<br/>sibling run_dir-only checks prior_purged + facts 1-8; compact-month holds bodies under history_lock until ALL owners purged"]
    EN -- "foreign:claude:* / foreign:antigravity:*" --> FD["unowned/unmarked check + live in-use check<br/>-> deleting (members_json) -> plain unlink -> purged"]

    AR --> IU{"all facts 1-9, sibling drain,<br/>& live in-use hold?"}
    NG --> IU
    IU -- "no / failed or refused capture (code:detail) / not known" --> WD["withdrawn (why preserves code:detail)<br/>(later run may re-plan rowed)"]
    IU -- "yes" --> TB["separate short engine.sqlite3 BEGIN IMMEDIATE tx (never nested with archive.sqlite3):<br/>_verify_all_9_facts_in_tx rechecks facts 1-9 + stored_turns readback + stale-manifest check<br/>-> CAS deleting (members_json; archive_path NULL on Neon)<br/>X12 refuses marks, rings, seating, reopen, load, fork"]
    TB -- "stale manifest (sibling already purged C)" --> WD
    TB --> LR{"last read before first delete"}
    LR -- "changed" --> WD
    LR -- "same" --> DL["delete exact members<br/>(OpenCode: DELETE leaves first;<br/>Neon: run_dir, brain, annotations, .db last)"]
    DL --> EQ{"zero members remain<br/>(and archive verifies on Claude/OpenCode)?"}
    EQ -- "yes" --> PU["purged"]
    EQ -- "crash or mismatch" --> TB2["stays deleting: step 1 (rowed) / --apply (foreign)<br/>finishes under history_lock (+ _neon_ofd_locks on Neon) from archive manifest or members_json"]
    PU -- "archived Claude & OpenCode ONLY<br/>(Neon refuses antigravity_not_archived)" --> RS["restore -> restored<br/>(never auto-purged again)"]
    WD -- "later run (rowed)" --> PL
```

## 2. History capture, sweep (`J2` X-12 gated), `archive.sqlite3`, and serialized restore

```mermaid
flowchart TD
    CapTimer["oc-history-capture.{service,timer} (15m, pause-class system unit)<br/>scripts/history_capture_units.py gated via X-12 oc_tripwire.check_timer_registry_for_enable (J2)<br/>oc.sh history capture · literal TimeoutStartSec >= 1 h (Dan [ap:ERSQ0A]) · ExecStopPost="]
    SwpTimer["oc-history-sweep.{service,timer} (daily, pause-class system unit)<br/>scripts/history_capture_units.py gated via X-12 check_timer_registry_for_enable (J2)<br/>oc.sh history sweep · literal TimeoutStartSec >= 4 h (Dan [ap:ERSQ0A]) · ExecStopPost="]
    DevWork["Development roots & snapshots (§3.9.10)<br/>oc.sh worktree add -> dev_roots<br/>oc.sh sessions -> snapshots · neon_gate"]
    Sources["Conversation byte discovery ONLY<br/>Claude: Room transcript_path + ~/.claude/projects/*/*.jsonl (claude_records.py)<br/>OpenCode: GET /api/session + messages (opencode_records.py)<br/>Antigravity: Room/F2 source via pure agy_records.py (local GENERIC/MODEL closure,<br/>required committed_end &amp; incomplete_tail, physical-offset witnesses)"]
    RoomAttr["Room (I-4 / I-15 / F2)<br/>Claude parent: Room.session('cc-'+uuid) · subagent: Room.session('cc-'+parent)<br/>OpenCode: Room.session_chain(ids) · normalize_role(None) ALWAYS None<br/>Room.marks(kind='name') · Room.purge(sid) sole purge-state gate (purged/deleting refused)<br/>oc.sh room purge &lt;target&gt; [--json] read-only PK door -> Room.purge(target)"]
    Archive["oc_history.py (SOLE writer) -> archive.sqlite3 + fail-closed ExportIndex<br/>global history_lock -> per-key history_session_locks in write_session (when _session_locked=False); ZERO F_OFD_SETLK<br/>write_session: pure archive writer (exact-witness False, older_capture -> ArchiveWriteRefused,<br/>zero legacy pruned_at gate, archived_at advances past old pruned_at)<br/>capture_neon: forwards allow_incomplete (re-raising IncompleteTranscript before ValueError so live/dry-run<br/>incomplete parallel EOF defers without archive/capture-fact write; final purge &amp; live_witness stay strict),<br/>Room.purge gate + ArchiveWriteRefused -> archive_write_refused (never bogus checksum error)<br/>usage_db_turns witness · Neon reduced-History capture fact (separate short engine.sqlite3 tx)"]
    DryPlan["history_trim.plan (oc.sh history prune --dry-run)<br/>Reads Room.trim_facts(S) ONLY<br/>bare None / not recorded ALWAYS holds"]
    Restore["history_trim.restore (global history_lock -> key-closure history_session_locks, non-blocking, zero sleep-poll)<br/>dispatches on stored backend column:<br/>claude: host-record.json + no-replace os.link<br/>opencode: parent-first GET 404 -> oc_import_session + settled-prefix compare<br/>antigravity: pre-cutover antigravity-agy-*.tar.gz files-only os.link read-only until aged out;<br/>post-C7 (no .tar.gz) refuses antigravity_not_archived"]

    CapTimer --> Sources
    SwpTimer --> Sources
    Sources --> RoomAttr --> Archive
    SwpTimer --> Archive
    DryPlan -. "verified() only<br/>(never attribution cols)" .-> Archive
    Restore --> Archive
    DevWork -. "F2 companion tables in engine.sqlite3" .-> DryPlan
```
Parked capture, everyday-only retention and the two attested close doors (close spec `[ap:8A9S5O]` rev 14). Candidate selection precedes the empty-`purges` return and selects `everyday` only; whether the sweep should ever close idle-parked freestanding keep-open sessions stays escalated to the Manager, neither decided nor cut here.

```mermaid
flowchart LR
    OPEN["logical-open Room.open_sessions"] & PARKED["Room.parked_sessions"] & ACTIVE["purges_active"] --> CAPTURE["History capture (set union)"]
    PARKED -->|"everyday only; before empty-purges return"| SWEEP["sweep_purges candidate selection"]
    SWEEPJOB["job:oc-history-sweep · purge_sweep"] -->|"explicit request_close admission; no started_by_job equality"| CLOSE["oc_seat.close_session"]
    CLI["Manager oc.sh history purge<br/>I-3 session caller; attested_actor=False"] --> CLOSE
    CLOSE --> X6["X6 pending"] --> NOTICE["existing notice"] --> DELETE["existing purge state machine"]
    MEM["job:oc-mem-claims one-hour timeout"] -->|"direct close_session(attested_actor=True); adapt dict return"| CLOSE
    CLAIMS["claims.py:946 / claims_store.py:807"] --> ROWCLOSED["Room.session_is_closed -> sessions.row_is_closed"]
    DROP["messages.drop_body"] --> ROWCLOSED
```

- **Builder seams:** `history_trim._page_everyday_unclosed` pages `Room.parked_sessions(reason='everyday')` and keeps unflagged rows; the attested systemd sweep closes each through `oc_seat.close_session(..., attested_actor=True, purge_sweep=True)` (Core re-reads the stored `parked_reason == 'everyday'` inside `request_close`), records `result['parked_closed']` and per-target `parked_close` failures, and a session-caller sweep closes none. `history_trim._close_everyday_target` is the explicit purge's close (`purge_one(require_caller=True)`), leaving active and idle rows to the existing trim facts (`purge_row_not_found`). `oc_history._neon_inventory_from_room` adds every `Room.parked_sessions(engine='antigravity')` page to the logical-open and `purges_active` rows.


## 3. Store tables, as-built `[ap:AOSNVP]` 1A–1D state, and retired paths

- **F2 tables in `engine.sqlite3`:** `purge` module (`purges`, `purge_uses`, `history_captures`), plus companion modules `dev_roots` (`dev_roots`), `snapshots` (`snapshots`), and `neon_gate` (`neon_gate`).
- **Landed `[ap:AOSNVP]` Items 1A–1D behavior:**
  1. **Item 1A (History capture visibility):** `oc_history._archive_body` collects post-C7 managed Neon rows (`boot_id IS NOT NULL`) with missing or blank `transcript_path` into `report['neon_without_transcript_path']` during ordinary capture (preserving explicit-target `capture_source_missing` failure), and `oc_history.capture_summary` projects the integer count plus up to 10 bounded IDs (`_summary_text(value, 48)`) into `meta['last_capture']`, `sweep_summary`, and CLI stdout.
  2. **Item 1B (Claude carried-path fence):** `history_trim._resolve_claude_rowed_paths` invokes `_claude_carried_archive_path` strictly when no transcript path is resolved and `facts.get('boot_id') is None` (pre-C7 carried Claude rows); post-C7 null-path Claude rows hold `PurgeHold('transcript_path_not_recorded')` with zero `projects/` scan while recorded and explicit `--path` routes keep their existing semantics.
  3. **Item 1C (R4 bounded held-purge notice display):** `history_trim._format_plan_notice_body` lists every planned entry completely and bounds the held section under 4,096 UTF-8 bytes using pure single-line whitespace collapse + UTF-8 byte clipping (`_clean_notice_token`, limits `48`/`16`/`80`/`64`), inline for `<= 25` rows and grouped by committed `(purges.engine, reason.partition(':')[0])` (`<= 25` groups + overflow) for `> 25` rows, always appending `Full held list: oc.sh history purge --list` when held rows exist; `sweep_purges` tracks committed `purges.engine` on both `fresh_active` and transaction-recheck paths while leaving stored `purges.why`, public `result['held']` `(target, reason)` tuples, and `P empty -> no notice` untouched.
  4. **Item 1D (dead switch retirement):** `config/session-history.json` and `oc_history_settings.py` (`DEFAULTS`, `Settings`, `load`) hold the 12 active keys only, and `history_trim.plan()`, `oc_history.status()`, and Manager App Help (`ab-s-trim`) no longer expose the dead legacy switch.
- **Pre-cutover Antigravity originals (`§7.4:186`):** existing pre-cutover `antigravity-agy-*.tar.gz` archives retain read-only files-only `os.link` restore (`_restore_antigravity_original`, readable not resumable, zero host rows) until they age out; post-C7 Neon sessions write zero `.tar.gz` originals and restore refuses `antigravity_not_archived`.
- **Deleted mechanisms (`[ap:HAOAN5]`, `[ap:TNKX15]`, Unit 7 LOCK):** foreign-file quarantine folder and undo moves, host-assisted Neon native restore and `host.sqlite3` tombstones, 30-day file-time unnamed Neon sweeps, `history_host_prune.py`, `history_restore_proof.py`, `session_times` mtime/epoch-0 fallbacks, regex turn classifiers, and `history_trim.py` adapter class hierarchy (`ClaudeTrim`/`OpenCodeTrim`/`NeonTrim`).

- **Desk D-744 (`[ap:S17HOI]`) unreadable per-PID `/proc/<pid>` rule:** during dev-root (`oc.sh worktree remove`, `oc.sh dev_artifacts clean`) and Claude purge `/proc` passes, any positive readable `cwd`, `cmdline`, `fd`, or `~/.claude/sessions/<pid>.json` match still holds, and an unreadable `/proc` root still holds fail-closed; unreadable per-PID `/proc/<pid>` entries (`EACCES` / non-dumpable boot daemons) are counted honestly as `proc_unreadable: N` and do not hold (*Tolerated:* a non-dumpable process sitting inside a dev root or holding an unreadable entry is not seen).
- **Development-root invocation exemption:** `oc_dev_artifacts.check_proc_in_use` remains the single scan owner for worktree removal and development-root cleanup. One live `/proc/<pid>/stat` field-4 parent-link walk from the remover identifies self and ancestors, which skip only command-line matching; own-UID cwd checks still run for them. Every other process retains the existing matcher and refusal. An unreadable parent link stops discovery without a new refusal or duplicate unreadable-entry counts.
- **Actual OS lock coverage and separate short single-database transactions (verified in `oc_history.py` & `history_trim.py`):**
  1. **Global `history_lock`** (`<lock_dir>/history-run.lock`): non-blocking `LOCK_EX | LOCK_NB` across every mutating History/purge/replan/compact-month/restore entrypoint (`capture`, `archive`, `capture_neon`, `compact_month`, `purge_one`, `purge_batch`, `replan_purge`, `restore_purged`, interactive `sweep` / `sweep_purges`); kernel-blocking `LOCK_EX` strictly for attested `job:oc-history-sweep`. Ordinary capture shares this single unified lock (no separate capture lock exists).
  2. **Per-key `history_session_locks`** (`<lock_dir>/history-sessions/<sha256(key)>.lock`): acquired only by `oc_history.write_session()` when `_session_locked=False` (ordinary capture/archive and standalone `capture_neon`) and by `history_trim` restore flows (`_restore_from_f2_purge`, `_restore_{claude,opencode,antigravity}_flow`). Neither Claude/OpenCode purges nor Neon purges (`capture_neon(..., under_purge_lock=True, _session_locked=True)`) take `history_session_locks`.
  3. **Native SQLite OFD locks (`_neon_ofd_locks`):** Linux `F_OFD_SETLK` (`F_WRLCK` on SQLite's lock byte range of sorted `conversations/<cid>.db`) is acquired only on final Neon purge (`_execute_rowed_purge`, `_execute_foreign_purge`) and Neon `deleting` recovery (`_recover_deleting_rowed`), strictly after `history_lock`, and never on ordinary live capture or `compact_month`.
  4. **Transaction seams:** SQLite writes run in separate, short, single-database `BEGIN IMMEDIATE` transactions (`archive.sqlite3` in `write_session`, `engine.sqlite3` in `_upsert_history_capture`, `_verify_all_9_facts_in_tx` → `deleting` CAS, and `_commit_purged`), never nested across databases and never conflated with the outer `history_lock` OS flock. Before unlinking Neon files, `_verify_all_9_facts_in_tx` rechecks all nine facts (including marks, quiescence/drain, sibling owners, active `purge_uses`, and `history_captures` + `stored_turns` readback) inside `engine.sqlite3` `BEGIN IMMEDIATE` before CAS into `deleting`.
- **Landed `[ap:82ZNOZ]` rev 2 / `[ap:VTKLWH]` sole purge truth, error-detail, and read-only PK observation state:**
  1. **Sole canonical purge gate (`P1`, `scripts/oc_history.py`):** `write_session()` deletes the retired `old['pruned_at'] is not None` write guard, returns `False` strictly for exact-witness idempotence, raises typed `ArchiveWriteRefused('older_capture', ...)` on strictly older snapshots, clears `pruned_at = None`, and advances `archived_at` strictly past both `old['archived_at']` and legacy `old['pruned_at']` for monotonic `export_archive()` and offline `rebuild()`. Canonical `Room.purge` enforcement (`purged`/`deleting` refused; Room errors fail closed) runs strictly outside `archive.sqlite3` transactions via `_canonical_purge_refusal(reading, session_id)` in `capture_neon()` and `_archive_body()`. `capture_neon()` maps `ArchiveWriteRefused` directly to `NeonCaptureError('archive_write_refused', ...)` before `stored_turns` readback (never emitting false `body_sha256 mismatch`).
  2. **Uniform `NeonCaptureError` detail preservation (`P2`, `scripts/history_trim.py`):** All seven `except history.NeonCaptureError as error:` sites (`_neon_reduced_history_gate` x5, `_execute_rowed_purge` x1, `_execute_foreign_purge` x1) route through `_neon_capture_hold(error)` so `PurgeHold.reason` / `purges.why` retain `<error.code>:<detail>` while `_format_plan_notice_body` continues grouping by `reason.partition(':')[0]`.
  3. **Read-only primary-key purge observation (`P3`, `scripts/oc_room.py`):** `oc.sh room purge <target> [--json]` delegates directly to existing `Room.purge(target)` through strict read-only `Room.open` (`_command_verb` False), returning exit `0` for rows, `4` for `not_found`/`store_missing`/`store_maintenance`, `5` for `unknown_coverage` (including `@_query` reader-floor failures), `75` for startup `stale_build`, and `2` for `invalid_argument` (`--fresh` / blank target). No inferred completion from `purges_active` absence, no new locks, and bounded staleness on standalone `oc.sh history export --all` stays tolerated.
- **Landed `[ap:1QSDVF]` revision 2 parallel-batch History witness and deferral contract (`scripts/agy_records.py`, `scripts/oc_history.py`):**
  1. `reduce_antigravity(..., allow_incomplete=False)` requires exact `decoded['committed_end']` and `decoded['incomplete_tail']` (no `max(end)` or logical-last-row fallback), raises `IncompleteTranscript('incomplete-parallel-batch')` when held, sorts `antigravity-transcript` witness records strictly by physical byte offset so `_older_capture(new, old)` retains monotonic physical-prefix comparison across append, and sets `reduced.raw_bytes = decoded['committed_end']` unconditionally.
  2. `capture_neon` forwards `allow_incomplete` to `reduce_antigravity` and re-raises `IncompleteTranscript` before its `(AgyRecordError, ValueError, OSError)` catch. Live 15-minute capture and dry-run `_archive_body` pass `allow_incomplete=True` and record held parallel EOF under `report['incomplete']` without writing to `archive.sqlite3` or `history_captures`. `Sources.live_witness` and final `history_trim.purge_one` keep the strict default `allow_incomplete=False`, preserving `capture_decode_failed:step_order_invalid` holds before any native deletion.
