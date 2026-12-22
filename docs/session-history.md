# Session history

> Destination 2 guide reconciled against joined F2, Unit 7, `G1` (`2d83ecb7f`), `G2` (`cd8e2baf1`) and `J2` (`b9ab748e7`) at `d2/part2 @ c0d11e6e1`.

`bash scripts/oc.sh history …` keeps reduced conversations from Claude Code, OpenCode and Antigravity/Neon in `archive.sqlite3`. It is conversation history, not current program or session state. Ask `oc.sh room` for that state; History never decides it from transcripts, titles, cards or archive metadata.

The reduced copy retains prompts, answers, native identities and clocks, and supported tool-call input previews of up to 120 Unicode characters. It does not retain thinking, tool output or attachments as a lossless conversation backup. Missing clocks stay unknown.

Architecture: [native stores](architecture/opc-engine-stores.md), [purge and restore](architecture/opc-trim.md), and [Workflowy archiving](architecture/opc-archive.md). Database Design [ap:CQBBJZ] §3.9 owns the purge predicates; Unit 7 [ap:Z2IMWS] owns History.

## Stores and readers

| Home | Owner and purpose |
|---|---|
| `~/.local/state/opencode-companion/history/archive.sqlite3` | `oc_history.py`, the sole writer of reduced History for all three engines. |
| `‹library_dir›/history/session-history-YYYY-MM.jsonl.gz` | Verified period images used to rebuild History. |
| `‹export_dir›/full-originals/YYYY-MM/` | Verified Claude and OpenCode full originals written before their live copies are purged. |
| `engine.sqlite3` through Room | Session engine, recorded paths, program scope, stopped state and activity, marks, purge state, developer roots and snapshots. |

The strict settings loader is `oc_history_settings.load`, reading `config/session-history.json`. The Manager Library is normally `/mnt/e/__daniel347x/__Files/ManagerLibrary`. Behavioral tests pass isolated paths for the archive, exports, Library, locks and measurements; a new HOME alone does not redirect an absolute Library path.

Content readers receive the engine and its recorded source, not an id-prefix guess:

- Claude uses `claude_records` at the recorded `transcript_path`; subagent attribution comes from the parent's Room row, with unrecorded fields left null.
- OpenCode uses `opencode_records` and the native message API, with all pages consumed.
- Neon uses the pure `agy_records` decoder at the recorded `transcript_full.jsonl` path. Unit 7 writes and verifies its reduced body in `archive.sqlite3`, then records the reduced-History fact in a separate short `engine.sqlite3` transaction. That fact is read back before its spool can be purged.

Post-C7 speaker provenance comes from the sending act. Existing V4 attribution is readable as `archival-legacy`, never recomputed into a new claim about who spoke.

## Commands

All examples use the repository launcher, `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh`.

```text
oc.sh history capture
oc.sh history archive --all
oc.sh history archive --program [ap:P]
oc.sh history archive --session claude:cc-UUID opencode:ses_ID
oc.sh history archive --session antigravity:agy-UUID
oc.sh history verify --all
oc.sh history export --all
oc.sh history export --month YYYY-MM
oc.sh history status
oc.sh history prune --dry-run
oc.sh history purge --key KEY
oc.sh history purge --key KEY --replan
oc.sh history purge --batch BATCH_FILE --apply
oc.sh history restore claude:cc-UUID
oc.sh history restore opencode:ses_ID
oc.sh history rebuild --from-exports EXPORTS --to NEW_ARCHIVE
oc.sh history facts --backfill --limit 20
oc.sh history compact-month YYYY-MM
oc.sh history clear-unauthored-mail-turns [--dry-run | --apply]
```

Use the exact key the command prints. A session's engine comes from its recorded row; these example keys illustrate names, not a routing algorithm. `archive` and `verify` retain their explicit selectors and dry-run forms. A failed source or malformed existing backup is reported by name, not interpreted as an empty archive. A complete-line source boundary is not guessed from file age.

These are command shapes; replace the key, file and month placeholders with
actual operands. `facts` requires `--backfill`; `--limit` is optional.
`compact-month` requires a positional month or `--month MONTH`, with `YYYY-MM`
or `unknown` as the supported month shape. Facts backfill fills missing
optional facts and publishes period images; month compaction drops cached
reduced bodies only after its existing export and purged-owner checks.
`clear-unauthored-mail-turns` defaults to read-only `--dry-run`; `--apply`
updates V4 Manager `session_turns` rows matching null-author Mail deliveries
from `dan` to `unknown_legacy`, advances their sessions' `archived_at`, and
marks affected export periods stale in one transaction under History's locks.
They are archive-writing operations, not capture or native restore.
For purge, `--replan` requires `--key KEY`, and `--batch BATCH_FILE` requires
`--apply`. The batch operand is a UTF-8 file of targets, not a batch id; empty
lines and lines beginning with `#` are skipped.
These conditional operands are not a new required flag for ordinary `capture`
or `status`; the existing no-apply one-key purge form is a preview.

The 15-minute `oc-history-capture.timer` and daily `oc-history-sweep.timer` run independently of the App. Capture keeps changed conversation content; sweep runs the owned capture/export/purge work. Each watched run has its own systemd deadline and stop report. The combined installer (`scripts/history_capture_units.py`) handles capture, sweep, daily archive and census timer pairs, validating their declared managers and paths against `config/field_ownership.toml` via `oc_tripwire.check_timer_registry_for_enable`. Installation and enabling are the authorized operator's act, not a side effect of reading History.

The declared capture schedule is not a capture-completion deadline or evidence
that a timer is installed, enabled or successful. Complete fifteen-minute
coverage remains required. Capture takes the shared History lock without
waiting; an occupied lock can stop that attempt. For a returned capture report,
state and exit code use `failed` and `unresolved`. Inspect `incomplete`,
`deferred` and `neon_without_transcript_path` separately: they can be nonempty
with state `ok` and exit 0, which is not complete source coverage. Source errors
remain reported failures rather than empty conversations. Complete capture and
failure diagnosis remain requirements, not guarantees supplied by a schedule.
`history status` reads stored receipts and capture-timer status, not a new
native-content scan; its archive-presence label is not a coverage certificate.

### Read the recorded capture gaps

`oc.sh uncaptured --backend all` compares the usage ledger with reduced History.
The default backend is `opencode`; `--backend all` selects OpenCode, Claude and
Antigravity. `never` means a ledger session has no History row. `stale` means
both activity clocks are known and the ledger's last call, falling back to its
first call, exceeds History's activity clock by more than 60 seconds. A row
whose relevant clock is absent is not thereby classified as stale.

Optional `--include-born` requires both `--since` and `--until`. It pages
`Room.sessions_born` for recorded births inside that inclusive interval and
adds selected-backend sessions absent from both databases. This is not a
native-store census or proof that every conversation was captured. For example:

```text
oc.sh uncaptured --backend all --include-born --since 2026-12-19T00:00:00Z --until 2026-12-20T00:00:00Z --all
```

For ledger rows, `--since` filters the last call, falling back to the first,
while `--until` filters the first call; it is not a last-call upper bound.
These ISO times use Eastern time when no offset is supplied. Source horizons
describe all rows for the selected backend, not just the time-filtered gaps.

Text keeps all stale rows and rows less than 24 hours old, then fills toward
20 displayed rows with the newest remaining rows; the first group can exceed
20. `--all` removes that display cap and `--json` emits every selected row.
They do not enlarge the selected backend or time window. A gap report writes
nothing and verifies neither reduced content nor a lossless backup.

## Purging a live copy

The F2 purge is the one deletion route for rowed conversations. The automatic
sweep selects recorded stopped sessions at the configured `retention_days`
cutoff from `last_activity_at`, inserts pending rows and plans eligible targets
with a notice to `role:inbox`. A later run acts only after that notice has passed
and the current deletion checks still hold. Unset retention plans no new targets;
recovery of an interrupted deletion remains separate.

`history purge --key KEY` previews one target; add `--apply` to request the
separate explicit purge. That route uses its existing explicit-purge checks,
not automatic retention-age or plan-notice admission. A returned plan stays
held until an explicit replan or apply; it is not silently reissued.

The keyed preview and apply share F2's native observations and nine-fact
assessment in `history_trim`, including the carried-row reboot rule and the
same `--path`, `--transcript-path` and `--no-transcript` inputs. Room identifies
the target even before it has a History or purge row. Preview reports current
holds separately from `required_actions`: a stop, pending-row insertion,
capture, original publication, explicit waiver, prior-boot use reconciliation
or deleting recovery that apply still needs to perform. Those actions are not
recorded facts or promises of later success. Preview writes no managed facts,
History content or native files; its Neon lock probe observes conflicts without
acquiring a lock. Apply still takes its existing locks, performs preparation
and rechecks the real facts inside the deleting transaction. Keyed
`prune --key KEY --dry-run` uses the same assessment; the unkeyed inventory
preview remains a separate legacy report.

`Room.trim_facts` and the F2 readers supply the facts. Keep marks, session stars, active messages, waiting rings, owed work, program scope, process state and recorded native use are not reconstructed from a ConductorState, socket text or a recent timestamp. A fact that reads `not known` holds the purge. A load or fork records its use through X12 before the native effect; the deleting phase fences conflicting acts.

| Engine | Before deletion | What remains and what can be restored |
|---|---|---|
| Claude | Capture and verify the removal closure (separating regular files from kernel-typed `S_ISFIFO` `runtime_channels` in `run_dir`); publish and read back a SHA-256-verified v1 `.tar.gz` archiving remaining regular bytes (including legitimately zero-length retired stdout) plus typed FIFO metadata (`{name, path, kind: 'fifo', dev, ino}`, no FIFO tar payload; keyed preview validates the same channels without publishing); recheck recorded paths, process/drain facts and live in-use facts; unlink verified regular files and `(dev, ino)`-verified FIFOs, directories last. | Reduced History plus the verified original; `history restore` restores remaining regular bytes only (never reviving a FIFO or starting a session, and never reconstructing previously retired stdout). |
| OpenCode | Capture the native session and descendants, verify the original and live inbox/job/message conditions, then delete leaves first through the native API. | Reduced History plus the verified original; restore imports missing ancestors before descendants. |
| Neon | Final reduced-History capture and readback under F2's lock order and live-use checks. | Reduced History only for new purges; no new raw-byte tar archive and no new native restore. |

Neon's final purge capture takes `history_lock`, then the closure's native conversation database locks through `F_OFD_SETLK`; it does not take per-key `history_session_locks`. Ordinary live capture takes the shared History lock and per-key publication locks, not the final-purge native database locks. SQLite updates run in separate short single-database `BEGIN IMMEDIATE` transactions (`archive.sqlite3` vs `engine.sqlite3`). Shared native conversations and run-folder-only siblings follow the one F2 cohort rule; absence is not proof that another owner's capture happened. While a Claude or Neon session is running (`live_state == 'running'`), superseded drained stdout payload retirement belongs to the host (`Host.truncate_superseded_stdout`, [claude-headless-host.md](claude-headless-host.md)), not F2.

Unowned foreign Claude and Neon files are plainly deleted after the declared unowned/unmarked and live-use checks. Foreign OpenCode cleanup uses its live HTTP API. No extra undo ritual is required.

Completion is the purge owner's recorded `purged` fact after exact-member absence checks and, where an original exists, archive verification. An interrupted deletion stays recorded for the same executor to finish. It is not a host-row cleanup operation.

## Originals, restore and historical reading

Claude originals retain the transcript, its sibling/subagent files, remaining regular run files (including legitimately empty retired `stdout.bin`), typed `runtime_channels` FIFO metadata in `manifest.json` (format version 1, zero FIFO tar payload; older Claude v1 originals without `runtime_channels` remain readable by `read_original`), and manifest. OpenCode originals retain native session and message data. Each original's manifest binds its regular members and witnesses to checksums and its declared FIFO channels to exact `(dev, ino)` receipts for unlink and `deleting` recovery; restore verifies regular bytes, uses the stored backend, compares existing files rather than overwriting, and never recreates a FIFO or revives a process.

Restore is serialized by the History and session locks using OS flock, not a sleep loop. A restored Claude or OpenCode conversation is recorded as restored and is not automatically purged again. Restoring neither unseals nor stars its program and launches no work.

**Kept pre-cutover Neon exception:** existing `antigravity-agy-*.tar.gz` originals remain readable and support the existing files-only, no-replace restore until aged out. They are historical input only, never newly produced; the result is readable, not resumable, with no host rows recreated. New Neon purges have no original and return `antigravity_not_archived` on restore. Existing native originals may still be decoded offline by `read_original`.

History images contain the reduced bodies and their hashes. `history rebuild` verifies the images and publishes a new archive without contacting live sources. Historical viewers label their chosen source as History or full original; a live-read failure is not silently answered by another source.

## Marks, worktrees and Workflowy

Stars, Keep, bookmarks, notes and read marks remain available through their single owners and Room. Archiving a conversation does not erase those marks. A note or card is not a managed-state repair interface.

`oc.sh worktree add` records a developer root with the owning program; the corresponding cleanup reads `dev_roots`, not a folder's age or a prose artifact list. Generated snapshots likewise have recorded handles in `snapshots`; their titles never authorize deletion.

The shared development-root `/proc` scan exempts only the remover and its OS-proven ancestors from command-line matching, using one live `/proc/<pid>/stat` parent-link walk. Their own-UID cwd checks still run; every other process keeps the same command-line and cwd checks. An unreadable parent link stops discovery without adding a refusal or changing unreadable-entry counts.

Sealing, Workflowy cutting and conversation purging are separate acts. `oc.sh seal` records the lifecycle and closes its exact cohort; daily archiving handles retained sealed roots and `oc.sh archive_sealed` publishes verified whole-program archive facts to `operations.program_archives` (`G1`). Workflowy archival deletion still requires the verified-export contract. See [program cards](program-cards.md), [backup](backup.md) and [nexus-data](nexus-data.md).

- **Desk D-744 (`[ap:S17HOI]`) unreadable per-PID `/proc/<pid>` rule:** during dev-root (`oc.sh worktree remove`, `oc.sh dev_artifacts clean`) and Claude purge `/proc` passes, any positive readable `cwd`, `cmdline`, `fd`, or `~/.claude/sessions/<pid>.json` match still holds, and an unreadable `/proc` root still holds fail-closed; unreadable per-PID `/proc/<pid>` entries (`EACCES` / non-dumpable boot daemons) are counted honestly as `proc_unreadable: N` and do not hold (*Tolerated:* a non-dumpable process sitting inside a dev root or holding an unreadable entry is not seen).
