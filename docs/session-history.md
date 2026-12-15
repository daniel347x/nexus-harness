# Session history

`bash scripts/oc.sh history …` keeps Claude, OpenCode and Neon conversations together,
independently of either live store. It saves prompts, answers and a 120-Unicode-
character compact-JSON input preview for each tool call, with its status and any
child conversation link. It saves **no thinking, tool output or attachments**.
Native fork transcripts retain their copied base conversation, in file order.

Neon keys are `antigravity:agy-<host UUID>`. History and live Manager memory use
the same pure on-disk adapter, `scripts/adapters/agy_transcript.py`, without waiting
for a host card or copying native bodies into the host store. Exact UUID5 turn
identities and native clocks are retained; metadata, thinking and injected tool
results are omitted, and the reduction still carries no tool previews. Automated
inputs are attributed from read-only Send metadata, never host receipt IPC.
Each capture witnesses the native files' identities and complete-line prefix
hashes; an older overlapping capture cannot replace a longer prefix.

Neon participates in capture, sweep, monthly export, rebuild, verification and
the App's read-only History view. Its execution can be trimmed after a current
closed-with-proof card, while the host advertises `forget_neon`. Native
conversation removal is separate: History requests it
only while the host advertises `forget_native`; History never deletes a native file.

Archiving and dry runs delete nothing. Only an explicit `history prune`, or a
sweep with trimming enabled, removes verified live copies, and only
after writing each one's **full original**, compressed and read back, beside the
backups (§ *Full originals*). `junk`
removes only the Claude host's empty-sid derived-row residue, not
conversations. The pane's History reader is separate: no reducer is imported
into a request thread.

## Files

| File | Purpose |
|---|---|
| `~/.local/state/opencode-companion/history/archive.sqlite3` | Working SQLite archive on WSL ext4; directory 0700, file 0600; WAL, FULL synchronous commits, 10-second SQLite busy timeout |
| `E:\__daniel347x\__Files\ManagerLibrary\history\session-history-YYYY-MM.jsonl.gz` | Complete monthly backups in the Manager Library, the one Windows folder Dan backs up (`/mnt/e/__daniel347x/__Files/ManagerLibrary/history` in WSL) |
| `…\ManagerLibrary\history\full-originals\YYYY-MM\<backend>-<id>.tar.gz` | One trimmed conversation's full original each, written by the trim before it deletes anything (`originals_dir`) |
| `…\ManagerLibrary\app-marks\` | Every mark store below, written in place; locks stay in WSL `lock_dir` |
| `…\ManagerLibrary\app-marks\program-seals.jsonl` | Append-only seal index, owned by `oc_seal_ledger.py`; a missing line means unsealed |
| `dirname(archive_path)/history.log` | Shared child/sweep diagnostics; existing `DiagnosticLog` bounds writes to 4 MiB, keeping about 2 MiB of recent tail on overflow |
| `dirname(archive_path)/history-operations.log` | Permanent restore/prune/backfill receipts from `history_log`; never rotated or selected by plan retention |
| `dirname(archive_path)/history-operations-legacy.log.gz` | Original mixed log preserved by `preserve_history_log`; durable evidence, not a cleanup candidate |
| `dirname(archive_path)/prune-plan-<UTC>.json` | Each real/dry trim run's unchanged plan; with `trim_enabled` on and `trim_plans_keep` set, its writer keeps the newest count independently of `retention_rules_enabled`, subject to reported errors/overlap; count is not a byte bound |
| `lock_dir/history-run.lock` | WSL `flock` compatibility fence: legacy binaries hold it exclusively; new captures, maintenance and session publications hold it shared. Separate admission and publication locks are described below |

The Manager Library (`library_dir`) holds `history/`, `item-favorites/`
(☆ single messages and tool calls, written by the pane), `app-marks/` (every other
mark) and `workflowy/` (Workflowy exports, the GLIMPSE extension's Archive folder).
The old daily copy, `marks/`, is retired: never read and may be deleted.
The working SQLite stores stay in WSL. Missing archive, export and ledger paths
are created by their writers; readers treat an absent archive or ledger as empty. A **missing archive
is never started empty over its backups**: every writing verb (`sweep`, `capture`, `seals`,
`export`, `archive`, `prune`, and so the seal's detached child and the daily
sweep) first rebuilds it from the images in `export_dir` (`seed_missing`,
the same path as `rebuild`); a bad image stops the writer instead. Republishing a
month never drops a conversation that is in the old image but has no archive row
at all: it is carried over verbatim (the header's `carried` count). Two archive runs may overlap: SQLite
serializes their transactions. Separate admission and per-session publication
locks (§ *Background operation*) let captures run beside sweeps without changing a
trim's verified rows. There is no conversation source cache, retry loop or TTL.
Conversation history and backups have no retention cap; the trim-plan
count rule below is separate. Telemetry uses `oc_telemetry`'s own existing read-only
sources and incremental cache.

## Reading and marking History

The Manager App's **📦 History** draws archived conversations through the same
desktop sidebar and phone Programs tree. Conversation content stays read-only.
**⋯ → Star / Unstar** and the lit margin **★** share the live conversation's
one `SessionPins` entry: `session:` + `archived.key`, including Claude subagents
and OpenCode children. A session ★ means “find this again”, trimmed or not.
Reads, lists, sweeps and live-universe selection never prune stars, notes or bookmarks
because a conversation or program is no longer live.

A program's **⋯ → Bookmark / Remove bookmark** sets the separate **🔖** in
both sources; its row carries a small 🔖. `Bookmarks` (the marks layer's `bookmarks` kind; `/api/bookmarks` is
kept as an alias) uses only `program-bookmarks.json`, keys `program:CORE`, with no effect on Cards,
live-list inclusion or trimming. A session's note lives apart from its star:
`SessionNotes` (the `session-notes` kind; `/api/session-notes` is kept as an alias) uses only `session-notes.json`, keyed by
the same `session:` key, shown on the row in both sources; archiving, trimming
and rebuilding never touch it. History keeps program ★, 📌, Keep/Clear, Undo
and card editing live-only; a current local card can be read without editing.

The per-program and global **★ Starred sessions** first collapse open trees,
then reveal the minimal paths to starred sessions across the whole archive,
including units not yet paged in. Existing `sessions?keys=` batches and whole-unit
reads bring in those paths without advancing Show more. Globally, bookmarked
programs also appear as collapsed roots, even without a starred session; the
per-program fold is unchanged by a bookmark. Shared ★/🔖 reads follow the
ordinary ten-second sidebar cadence, so another view needs no reload.

## Commands

Run commands through the launcher, from the checkout you want to use:

```sh
bash scripts/oc.sh history archive --all
bash scripts/oc.sh history archive --program ABC123
bash scripts/oc.sh history archive --idle 24
bash scripts/oc.sh history archive --session claude:cc-UUID opencode:ses_ID
bash scripts/oc.sh history archive --session antigravity:agy-UUID
bash scripts/oc.sh history archive --all --dry-run
bash scripts/oc.sh history sweep
bash scripts/oc.sh history capture      # what the 15-minute timer runs
bash scripts/oc.sh history install-capture [--dry-run]   # capture, daily sweep and census pairs, or compare unit files
bash scripts/oc.sh history verify --all
bash scripts/oc.sh history verify --program ABC123
bash scripts/oc.sh history verify --session opencode:ses_ID
bash scripts/oc.sh history export --all
bash scripts/oc.sh history export --month 2026-10
bash scripts/oc.sh history seals --backfill
bash scripts/oc.sh history facts --backfill [--limit N]   # once: the compact copy's facts for sessions archived without one
bash scripts/oc.sh history status
bash scripts/oc.sh history prune --dry-run
# On Dan's word, the Manager may perform one trim run:
bash scripts/oc.sh history prune
bash scripts/oc.sh history prune --key antigravity:agy-UUID [--now] [--dry-run]
bash scripts/oc.sh history prune --key antigravity-native:UUID [--now] [--dry-run]
bash scripts/oc.sh history host-prune [--dry-run] [--wait] [--limit N]
bash scripts/oc.sh history restore opencode:ses_ID
bash scripts/oc.sh history restore claude:cc-UUID
bash scripts/oc.sh history junk
```

`archive` without a selector uses `sweep_idle_hours`. `--session` takes archive
keys, not a display title. Output is JSON: counts, written keys, failures,
timings and export publications. `--dry-run` writes nothing and includes the
shared verification result for existing/candidate rows. It is optional, never
a prerequisite for archive, export or rebuild. A failed session is counted;
other sessions continue, and a later sweep takes it. The CLI exits nonzero
when its run has failures. Settings problems are reported by `status`, not
used to refuse work.

`capture` is `archive` with no idle filter: every conversation changed since its
last capture, open ones included, with no seal backfill, image export, full
`history_trim` pass or `last_sweep_at`. When `trim_enabled` is true, after
releasing the capture lock `capture` runs the bounded, non-blocking
`history_host_prune` pass (`scripts/history_host_prune.py`) to forget closed,
compact-History-verified Neon executions (relaxing R2's whole-life hold past
usage-ingest grace), missing-raw Claude orphans, plain sealed Claude sessions
and freestanding closed Claude workers/helpers via `Host.forget` /
`Host.forget_neon` after writing and verifying each full original (never
touching open sessions). It prints one bounded `history capture {…}` line,
including the existing host, OpenCode and optional telemetry phase timings in
`timing_seconds`. A half-written last line is a recorded skip (`incomplete`) that the next
run takes; the same transcript still torn and unchanged at the next run, or torn
for an hour, fails the run. A conversation its owner deleted after the run listed
it (a fresh OpenCode 404, a vanished transcript) is recorded as `gone`. An
unreachable source (the host, OpenCode, the transcript folder) fails the run; a
held capture admission lock or legacy exclusive run is an expected skip (exit 0).
`status` shows `capture_state` (`ok`, `failed`, `stale` past 45 minutes, `never`),
`capture_age_minutes` and `last_capture`.

`junk` starts `forget {empty_sid: true}` on the Claude host and prints admission
and health's `forget` progress until done or interrupted. The host deletes only
empty-sid `row_sets`, `rows`, `row_parts`, `row_keys`, `row_diagnostics` and
`row_incidents` in small background batches on its own connection; other sids,
global event/observation/quota records and files stay untouched. Ctrl-C stops the
monitor, not deletion; an interrupted host resumes the job after its next bind.
There is no confirmation or `--yes`. The database file keeps its size (no
`VACUUM`); SQLite reuses freed pages. On an older host the CLI prints one line
saying it needs the Manager's guarded restart, and exits without a deletion.
The Manager performs that restart, then runs `history junk` once.

Claude enumeration reads `~/.claude/projects` once (not its `.claude-work`
alias), including subagents and their `.meta.json` links. The host sees only
`list` with explicit execution-ID batches of at most 200 or a program selector;
its summary is stored verbatim. An unavailable host never causes a managed
session to be recorded as unmanaged. A program archive also records launches
that never produced a transcript; a conversation archived from its transcript
keeps its archived body when that transcript is gone. OpenCode history uses only
`oc_client` GETs, unfiltered and paged oldest first; parked warm forks are archived too.

### What History does not hold yet: `oc.sh uncaptured`

A conversation exists only in its live store until the 15-minute capture copies it
(open or not), so losing that store loses at most its last minutes; a recapture
lags its last call by up to about 15 minutes. `bash scripts/oc.sh uncaptured --backend all` lists those
conversations, read-only, grouped by program: the usage ledger's sessions with no
History row (`never`) or whose History copy is older than their last call by more
than a minute (`stale`). `--scan PATH` (repeatable, with `--skip TEXT` and
`--scan-newer WHEN`) adds OpenCode ids written in those files that neither database
knows (`named`), dated by the creation time the id itself carries; after a loss this
reaches past the ledger's last build. Default text output shows counts by backend and age,
every `stale` or `<24h` session, and the newest 20 sessions (`+N more older sessions · --all`;
`--all` prints every row). `--backend opencode|claude|all` (default `opencode`), `--since` / `--until`, `--all`, `--json`. It opens both databases `mode=ro` and
writes nothing. First used for the 2026-11-23 deletion of the WSL home.

## Trimming: archive first, Dan's switch

`history prune --dry-run` prints a grouped account for Dan: the programs and
conversations that would go, estimated bytes in each store, and the first rule
that keeps everything else. Every row is in `prune-plan-<UTC stamp>.json` beside
the archive. The dry run writes that plan and, with `trim_enabled` on and
`trim_plans_keep` set, can remove older matching plans through the same sole
writer independently of `retention_rules_enabled`; it is not a
read-only live probe. It never changes live conversations, archive, export, seal
or pin. OpenCode bytes are the archive's `raw_bytes` (message JSON,
not measured database pages); Claude estimates count transcripts, subagent and
run folders. Host database and OpenCode legacy-copy sizes are not measured.

The single `history_trim.plan` rule reports the first failing rule, in this order:

Every plan and deletion recheck first requires readable
`Room.active_session_references()` coverage and the host's open-escalation health
fields. Referenced sessions and sessions with open escalations stay. An unreadable
Room or escalation state holds the work rather than treating it as an empty set.
The 15-minute host pruner shares these gates. Both planners retain the
`first_launched_at` age floor even when recorded activity is older or absent.

1. **R1:** a conversation of no program (a fork, a Manager-direct quick worker,
   an old standing agent, an old Manager) goes once ended and idle at least
   `trim_freestanding_days` (7), judged by its tree's root. `freestanding_keeps`
   holds, whatever their age, the current primary Manager and every sub-session
   `oc.sh managers` lists (R5), the watch and the inbox and allocator agents, every
   parked seat base, and every live doorbell waiter's target (R3) and holder; if
   any of them cannot be read, every freestanding conversation stays. A live or
   busy one stays (R3), and so does a session-starred one (R4).
2. **R2:** a sealed program goes whole: the ledger must say it was sealed at
   least `trim_sealed_days` ago, and its seal note must still say `state: sealed`;
   seal-node creation time is not the age. The seal note is the one the index
   line names (for an archived root, in the seals Dock), else the root pointer's;
   both notes are HTML-unescaped before parsing, since some are stored with
   `&quot;`. Eligibility is the later of the configured seal-age deadline and
   seven days after `meta.keep_rule_since`, which the first Keep sweep writes
   once. The activation grace stays seven days even when `--older-than` overrides
   the seal age. The plan prints each sealed program's `eligible_at`.
   **A program that is not sealed** (no ledger line: never sealed, or reopened)
   is trimmed one conversation at a time: **a conversation goes once it has ended
   and its last activity is at least `trim_program_idle_days` (7) before the
   program's own newest activity, unless the program still needs it.** The
   newest activity is that of any of its sessions, the Conductor's included, not
   the clock; a program whose activity resumes after a quiet spell longer than 7
   days is measured as it was before it woke, for its first 7 days
   (`program_newest`), so a question to its Conductor after a holiday makes
   nothing trimmable by itself. Kept whatever their age (none of these looks at
   time): anything live or busy (R3); anything the program's state names, by
   session id (whole, or `cc-` + 8 hex, `ses_` + 8) or by socket handle, in its
   root note (registry rows, `policy`, `quick_state`: `worker_sessions`,
   `active_socket`, `support`, `fork_from`) or its ConductorState (`in_flight`,
   pre-passes, batons, handoffs, any prose); its newest Conductor (highest
   registry number, and the most recently active); every pre-pass, and every
   session another was forked from; every parked seat base; every leg a relay
   series' state file names (`~/.local/state/opencode-companion/relay/`, since a
   BACK resumes that seat); a session whose socket holds a `## PARTIAL`; a live
   wait's target or holder (R3); a current Manager (R5); a session ★ (R4). A
   program ★ does not hold a program that is not sealed. New programs are no
   longer starred at birth. `#oc-persist` (R6) holds the whole program, and so does
   anything unreadable: the host listing, OpenCode's status, the relay files,
   `freestanding_keeps`, the root note, its `program_interface` or `quick_state`,
   its ConductorState (by the `program_interface.state` pointer, else the one
   root child titled `⚙️ ConductorState ·`; it must parse), or a seal note the
   ledger lacks that is not `reopened` (`program_trim_state`). Workflowy is read
   only for a program with a candidate, once per plan, and the executor's
   recheck reuses that read.
3. **R3:** nothing in a sealed program may be live or waiting on any backend;
   in a program not sealed, the live conversation itself stays. Claude uses the
   existing busy and owner-proved-gone predicates; OpenCode uses its
   active-session API; Neon uses seam 1's `card/1` phase and closed-with-proof
   predicate (`process.state == 'absent'`, `process.absence_proved`, and
   `close.state != 'closing'`), and stays held under R3 until the host
   advertises `forget_neon`.
4. **R4:** the ★ store must be present, readable, parseable and carry `lineage`;
    otherwise every program is held. With that standing, a program's **Keep**
    mark holds a sealed program whole (`program is kept`), and so does its
    program ★ (`program is starred`), by Dan's ruling. A session ★ means
   "find this again": it does not hold a sealed program's trimming and stays
   set, with the History copy and full original kept; it does keep a
   conversation of no program, or of a program not sealed, live.
5. **R5:** a Manager conversation (either backend's role spelling) stays while it
   is current (`freestanding_keeps`), or when that directory cannot be read.
6. **R6:** a program carrying `#oc-persist` stays.
7. **R7:** every conversation the deletion removes must be archived, unchanged
   and backed up, with no kept descendant. That includes recursive
   OpenCode children and the Claude subagent folder. A kept child keeps its
   ancestors, and an unarchived live member reports `not-archived`.

The report ends with Managers / unsealed / held units / unverified counts.
`held_units` (Kept or starred programs and session ★s) is informational, not a trim gate.
Cheap exclusions name known archive/OpenCode members; the host is read
once for every record of no program or of a program not sealed, and for a
sealed program only once it passes the ledger-age and current-seal checks. A
program not sealed with trims shows the newest activity it was measured from.
Conversations already gone from the live stores (trimmed before, or removed by
hand) are one count, *Already gone from the live stores (in 📦 History)*, not
"Kept" lines. The report also says where the full originals go and how many
files the run would write.

Trimming has been on in the repository config (`trim_enabled: true`) since
2026-10-31. An explicit `history prune` uses the same rules. There is no
confirmation, force flag or batch cap; the first Keep sweep starts the seven-day
activation clock and sends its actual grouped plan, including dated holds, once
through the Manager on duty (`meta.keep_rule_card_at`). It is a notice, not a
standing item. Automatic sweeps keep
conversations restored by hand (and any ancestors whose deletion would remove
them), on both backends. Explicit `history prune` may still trim them. The
durable `restored_at` fact survives recapture, backup and archive rebuild;
repeating a completed restore does not change it.

`scripts/history_trim.py` owns the four trim operations: `run`, `plan`,
`trim_one` and `restore`. Its private Claude, OpenCode and Neon adapters own
inventory, original members, native removal requests and completion observations.
`oc_history.py` retains capture, archive queries, verification, read-only original
decoding and the commands; it does not keep another trim executor.

The one executor deletes children first through OpenCode's existing API
deleter (404 means already gone), or uses the host's `forget` verb when health
advertises it. Older hosts leave Claude conversations **waiting for the host's
`forget` verb**, not failed. Immediately before each action the same plan reads
fresh live membership/status, stars, and the full verification gate for every
conversation that action removes. A changed/unarchived descendant keeps its
ancestors, with the failing key in the result. The two original Workflowy
root/seal observations are reused, not a cached verification result.

Then, still before the deletion, the trim module writes that action's full
original (§ *Full originals*) and reads it back. A source that changed since
the check is a skip; a write or read-back failure is a skip and a failure. Either
way that conversation and its ancestors stay live, and nothing half-written is
left behind.

`pruned_at` is written after an OpenCode DELETE returns. A Claude background
job is not completion: the executor reads `state` once by id after acceptance
and records deletion only when `archived` is present and `forget_pending` is
clear. Otherwise it reports the conversation as *forgotten on the host,
recorded on the next run*; the next run observes the tombstone again.
The sweep observes once and continues. The one-key door waits up to 90 seconds
and prints the actual end, including a removal still in progress. Completed changes republish their months
through the existing complete, atomic export writer. Database files do not
shrink; their freed pages are reused, with no VACUUM.

`oc.sh sessions --prune [--dry-run]` is a front end on that **same plan and
executor**, now reporting both Claude and OpenCode. `--older-than 36h` overrides
`trim_sealed_days` for that run; without it the setting wins. `--program` keeps
its explicit program scope. Unattributed history always stays;
`--keep-unattributed` remains accepted but changes nothing. A plain prune does
not build the snapshot or read its own seal dates first. Dan's explicit
`oc.sh sessions --delete H` remains separate and unchanged.

`history prune --key KEY` uses that same rule for one recorded conversation.
`--now` changes only its age requirement: Keep, the ★, `#oc-persist`, live work,
program references, verified capture and the full original still hold. It is
not a force delete.

Once the host advertises `forget_native`, the sweep also examines at most 500
native directory names per run, retaining a wrapping cursor in History `meta`.
An unnamed conversation leaves after 30 quiet days, through a fresh full
original and the host's `forget_native` request, at most 20 per run. Named ones
stay with the ordinary program rule. Up to 50 forgotten executions' leftovers
get fresh originals too: no wait if unchanged since their forget, otherwise
the same 30 days. Index-only orphans and earlier-boot parked files reported as
aside are archived through this path; aside originals take free names and are
never replaced. Only the host removes files or index rows.

History's Neon execution inventory keeps the host feed's `{store, version}`
cursor and each page's cards in its own archive database, committed together.
Each run reads at most 50 pages of 200 cards. A new store identity resets that
cursor; catch-up spreads over runs and reports `inventory: catching up`.
No History command launches `agy` or lists every native conversation.

## The seal script's interface

`oc.sh seal` (`scripts/oc_seal.py`) is the one way a seal is written, for a
Manager and for the Manager App alike. Its contract is locked; the script's
docstring carries the same text.

```
oc.sh seal ‹program› [--via manager|app:phone|app:desktop] [--outcome completed|stopped|auto]
                     [--authority TEXT|--authority-file A] [--evidence H …] [--account FILE] [--session NNN] [--board H]
                     [--clear-star] [--no-archive] [--json] [--dry-run]
oc.sh seal ‹program› --reopen [--via …] [--authority TEXT|--authority-file A] [--session NNN] [--json]
oc.sh seal ‹program› --root-missing --authority-file A [--outcome …] [--json]      (Manager only)
oc.sh seal --unsealed [--under ‹handle› …] [--seal-notes] [--json]              (read-only)
```

`--authority-file A` reads the words whole from a file (`-` is stdin), as `--account FILE` already
does for the account.

- **`--via`**: `manager` (default) needs `--authority` (or `--authority-file`) and keeps the
  Manager-session stamp check. `app:phone` / `app:desktop` is Dan's own press:
  actor *Dan via the Manager App*, no session stamp (`.oc_config.json` is never
  read or written), the account composed automatically, the outcome rule
  enforced.
- **`--outcome`**: `completed` (Manager default), `stopped`, or `auto` (app
  default: `completed` when the record says finished and the card owes
  nothing, else `stopped`). With `app:*` a `completed` request on a record that
  does not say finished is sealed `stopped`, with a warning.
- **`--clear-star`** removes the program ★ after a confirmed seal and returns
  the removed entry for Undo. **`--no-archive`** skips the History archive
  child. **`--reopen`** is Unseal. **`--root-missing`** (Manager only) seals a
  program whose root is in neither Workflowy nor any archive, into the seals
  Dock. **`--unsealed`** lists unsealed programs and their status; `--under`
  keeps those whose root lies beneath **any** of the given handles (a union,
  not a range: before exporting a block of sessions, pass every session Dock of
  the block, or one container holding exactly the block) and warns when the
  seals Dock is beneath one; `--seal-notes` also checks every sealed program's
  seal note (the Manager App's hourly check). **`--json`** prints exactly one
  JSON object on stdout, whatever happens (an unexpected error is a refusal,
  never a traceback in its place), and the human transcript on stderr.
  **`--dry-run`** (Manager only) prints what would be written and writes
  nothing on any path: a new seal, Finish, Seal again, Unseal, a ★ to clear,
  and the development roots it would remove.

**JSON reply** (seal and reopen, schema 1): `action`, `core`, `program`,
`via`, `ok`, `result` (`sealed` · `resealed` · `finished` · `already_sealed` ·
`reopened` · `already_open` · `refused`), `outcome`, `seal`, `placement`
(`root` or `dock`), `root_archived`, `writes` (in landing order: `capture`,
`capture_dock`, `note_edit`, `pointer`, `index`, `archive_child`, `board`,
`star`, `development_artifacts_account`), `warnings`, `notes`, `refusal` (`{class, message}` or null), `star`
(`{key, entry}` for Undo, or null) and `message` (one plain line for a toast).
`--unsealed --json` answers `{schema, action: "list", ok, as_of, programs,
warnings}`, plus `seal_notes` with `--seal-notes`; a listing that fails answers
`ok: false`, `programs: null` and the reason in `warnings`, exit 1.

Sealing also cleans the exact roots on the program's own child titled
`🧹 Development artifacts`, after the live quiescence check and seal writes.
Its note has one `absolute path · what needs it · when it can go` line per root
(bullets and backticks are fine; Windows drive paths are translated for WSL).
The third field is exactly `at seal`, `keep`, a calendar date `YYYY-MM-DD`, or
`handed on to [ap:CORE]` naming the receiving program (uppercase ASCII base36 core).
Only `at seal` or a reached date releases a root; `keep`, future dates and handoffs
stay. Missing, empty or any other release stays **kept**, reported as
`release not readable: ‹text›`; neither need prose nor case or punctuation variants
decide release.
No list is reported as **unaccounted**, never reconstructed from filenames or age.

Each seal reply also carries `development_artifacts: {status, list, paths,
dry_run}`; each path has `path`, `need`, `release`, `status` and `detail`, plus
`clones: [{path, status, detail}]` when it contains standalone clones. Outcomes
are `removed`, `already_gone`, `handed_on`, `kept`, `failed` (or `would_remove`
in a dry run). The command prints each outcome and appends the list's account
to the seal note, preserving earlier accounts. Clean merged worktrees use
`git worktree remove`, never `--force`; dirty or unmerged ones stay. Primary
checkouts (directly under `__repos`, named by a Project Map, or with registered
worktrees), repository containers, homes, filesystem roots and the top-level
temp/cache directories themselves never go. A standalone clone inside a released
listed root is removed only when no other unsealed program's artifact list claims
it or an enclosing folder, no live session has a working directory inside it,
its tree is clean (including staged and untracked files), it has no stash, and
every local branch, HEAD and reflog commit is contained in remote-tracking refs.
No upstream is required; remote ancestry is read locally, without fetches.
Other-program claims include archived program records; current OpenCode runners
and live/busy Claude owners supply session directories. Unavailable evidence
keeps the clone with a reason. Each removed or kept clone is recorded in the
seal account. Symlinks are never followed out of a listed root.
Cleanup failures warn and never undo a seal; sealing an already
sealed program retries cleanup through the same hook. Unseal does no cleanup.

**Refusal classes:** `running` (nothing written) · `unreadable` (root in no
store, or the seal note the index names unreadable) · `transient` (Workflowy,
OpenCode or the host did not answer, or the write was deferred: press again) ·
`account` (WFB, blocked writes, a rate limit, an unexpected 403: pause until
Dan resumes, never re-send) · `uncertain` (a reply was lost: the next press
looks first) · `conflict` (needs a Manager: two typed seals, a missing seal
note on a live root, a pointer to an unreadable note, a root that is not a
program) · `locked` (still sealing elsewhere after 60 s) · `archived` (Unseal of
a seal note archived with its program; nothing written) · `dock` (the seals Dock
missing, archived or refusing) · `usage`.

**Exit codes:** 0 done (including nothing-to-do and the listing) · 1 refused,
nothing written · 2 usage · 3 refused or failed after some writes landed
(`writes` names them; pressing again finishes from there). A daemon that
doesn't answer when the client opens is `transient`, *Workflowy didn't answer.
Nothing written.*, exit 1; an unexpected error is `transient` (exit 1) before
any write and `uncertain` (exit 3) after one. The script's Workflowy client
opens a fresh connection for every request, so the daemon closing an idle
keep-alive connection (after 5 s) never fails a call.
Live direct-child notes travel through the existing scry file transport and its
owned-artifact cleanup, not as one large MCP response. Archived roots retain
the in-band stdlib-client read because the daemon forbids archive file output. Automatic daily seals
use the same root identity and done-quick reading as selection and admission;
their receipts retain the exact refusal class and message.

## Background operation and activation

After a successful seal capture and ledger append attempt, `oc_seal.run` starts
`nice -n 19 bash …/oc.sh history archive --program CORE` as a detached child.
It never waits for the child, and a start failure does not change the seal's
return code or undo its capture/pointer.

**The daily sweep runs without the App:** `oc-history-sweep.{service,timer}`
runs `oc.sh history sweep` daily, with `Persistent=true`, idle I/O priority and
a four-hour service timeout. The App's `HistorySweep` thread and its start are
removed; no App flag retains a second scheduler. Until an already-running App
restarts, its loaded thread can still launch a sweep, but the maintenance lock
prevents two sweeps from running together.

**The 15-minute capture runs without the App:** the system units
`oc-history-capture.{service,timer}` (in `scripts/systemd/`, installed in
`/etc/systemd/system`) run `oc.sh history capture` at :10, :25, :40 and :55, five
minutes before each `wsl-backup-15m` run copies History's database (`docs/backup.md`,
group D). Standard setup (`oc.sh backup units --install`) installs and enables
all three pairs from `history_capture_units.UNIT_PAIRS`: capture, daily sweep
and census. The same installer is `bash scripts/oc.sh history install-capture`,
run on the Manager's word as the user who runs History (it uses `sudo -n`
itself). Every unit uses the canonical stable launcher for published `origin/main`.
It is safe to rerun; `--dry-run` only compares the unit files.
Check `oc.sh history status` for `capture_timer` and `capture_state`, or
`journalctl -u oc-history-capture.service` for individual runs.

**Capture and maintenance have independent admission.**
`lock_dir/history-maintenance.lock` (`history_lock`) serializes sweeps and real
trims (`history prune`, `sessions --prune`, the sweep's own); only this admission
is re-entrant. `history-capture.lock` admits one capture at a time. New captures,
maintenance and archive-only publications also hold `history-run.lock` shared
through their protected work. Legacy binaries still need it exclusive, so an
already-running legacy sweep excludes capture until natural exit, with no
marker check or compatibility race. Capture never waits on either admission
lock; another capture or a legacy exclusive holder causes the existing expected
skip (exit 0). Maintenance waits up to 15 minutes per lock acquisition, then exits
1; a sweep that cannot start writes no `last_sweep_at`, so the next timer run
takes it.

**Publication locks protect only the keys being trimmed**, under
`lock_dir/history-sessions/`. Every session writer tries its key without waiting;
a busy key is reported as `deferred`, not unchanged or incomplete, and the
capture continues other keys. The next capture retries it. Each trim action
locks its whole planned removal closure before the fresh membership, status,
star and verification checks, through verified originals, deletion and stamping.
An enlarged closure stays live for replanning. The same verification gate runs
again after original creation; changed sources stay live. A deferred key either
remains live for capture or keeps its verified History copy and full original.
Atomic row/body/unit commits still reject older snapshots and trimmed-row
overwrites. Native source writers take no History lock: ended/idle eligibility
and fresh witnesses retain the existing race boundary at the backend.

A new sweep therefore adds no admission or publication-lock wait to capture;
SQLite retains its 10-second busy timeout. This is not a wall-clock bound on the
capture's own source reads or reductions. Exports remain read snapshots: a newer
capture can make an image stale, in which case verification refuses trimming
until the existing export writer heals it. Dry-run trims take no admission or
publication lock.

A sweep archives changed sessions idle at least `sweep_idle_hours`, refreshes
unit seal metadata, publishes every missing/stale export, and records its counts
and completion time. The trim also records `last_trim_at` and `last_trim`
(`trimmed`, `held` by rule, `failed`) in `meta`, shown by `history status`.
Each sweep atomically publishes `dirname(archive_path)/trim-status.json` for
the census's `history:trim` line, with UTC times and explicit failure status.
Only when `trim_enabled` is true does it then call
the same trim executor; when false it adds no trim plan or host/Workflowy call.
Within one trim run, relay state files are listed, reread and hashed at every
recheck. Only decoding and session-id extraction from identical bytes are reused;
changed bytes and read failures remain fresh, with no cached eligibility.
The first sweep (or full `archive --all`) also runs
the pre-ledger seal backfill once. It reads each known program root and uses
`oc_sessions.seal_created_ms` for sealed roots: two Workflowy reads per sealed
core. Reopened roots receive no ledger line. An unavailable seal creation time
uses the program's last activity, logged explicitly. A source-census failure
keeps the first-backfill marker pending even when some cores were discovered;
`seals --backfill` can also run it explicitly.

The sweep CLI prints a small acknowledgement: counts, bounded reason/id failure
samples and the plan path, never the full plan or growing detail collections.
Its full return, `meta.last_sweep` and full-result exit decision stay unchanged.
This projection and existing diagnostic bounding remain active independently.
Permanent receipts and preserved legacy gzip are never cleanup candidates.
Plan-count retention runs with `trim_enabled` on and `trim_plans_keep` set
(default 3), independently of `retention_rules_enabled`. Errors or overlapping passes can leave
surplus; the next successful quiescent writer converges, without bounding growing
plan bytes (later W3-U4/U5 work). No end-of-command rotator or new restart is added.

The CLI and seal trigger activate on publication. An existing App's daily
thread uses published scripts for its next child until the App restarts without
that thread; the new sweep timer starts only when the Manager installs the
units. A running child keeps its loaded code until it exits. No service is
restarted by the archiver. Trimming scripts activate on publication; `forget` activation is the
Manager's host restart, never something this command performs. Conversation
trimming (`prune`) is separate from the explicit empty-sid `junk` command.

## Settings

`scripts/oc_history_settings.py` is the **one loader**. Its `DEFAULTS` are
overridden by `config/session-history.json`, or instead by the file named in
`OC_SESSION_HISTORY_CONFIG`. Paths expand against the current HOME at each
load. Missing/unreadable files use defaults; unknown keys are ignored; wrong
types use their defaults and are listed once by `history status`.

| Key | Default |
|---|---|
| `view_window_days` / `view_wide_window_days` | 7 / 30 |
| `idle_unsealed_days` | 90 |
| `universe_idle_scan_minutes` | 10 |
| `sweep_idle_hours` | 24; the scheduler is the daily system timer |
| `export_grain` | `"month"` (`"year"` is also supported) |
| `archive_path` / `export_dir` | The paths above |
| `originals_dir` | `"full-originals"`: relative = a folder under `export_dir` (so it follows the backup folder); an absolute path stands alone |
| `library_dir` | `/mnt/e/__daniel347x/__Files/ManagerLibrary`: its `item-favorites/` and `app-marks/` are derived; `export_dir` defaults to its `history/` |
| `lock_dir` | `~/.local/state/opencode-companion/transcription-pane`: every mark lock, the cut-over's `marks-cutover/` and `history-run.lock`; never under `/mnt/` (refused) |
| `trim_sealed_days` | 7 |
| `trim_freestanding_days` | 7: a conversation of no program, ended and idle this long (Dan, 2026-11-27) |
| `trim_program_idle_days` | 7: in a program not sealed, ended and idle this long before the program's own newest activity; also the quiet spell after which a woken program is measured from before it woke, for this long (Dan, 2026-11-27) |
| `trim_enabled` | `false` shipped; the repository config sets `true` (Dan's automatic-trim switch) |
| `measure_dir` | `~/.local/state/opencode-companion/archive/measure`: `archive measure` result files only; override this too in measurement tests |
| `measure_keep` | 30 measurement results, newest by filename (below 1 keeps 1); no source retention effect |
| `retention_rules_enabled` | `false`; does not gate plan-file rotation, diagnostics or the small sweep acknowledgement |
| `trim_plans_keep` | 3 newest exact-name plans with `trim_enabled` on and this count set (below 1 keeps 1); own pass protected, errors/overlap may leave surplus; count does not bound bytes |
| `seals_dock` | `28738ef5-…`: the local Dock 🔒 Seals of archived programs (under ARCHIVES in Manager Sessions), where `oc.sh seal` puts the seal note of a Workflowy-archived root |
| `seal_board` | `[ap:QHUADA]`: the Board whose row a full program loses when it is sealed from the Manager App |

**For behavioral tests or measurements, override all five output paths** (`archive_path`,
`export_dir`, `library_dir`, `lock_dir`, `measure_dir`) in a scratch config; a relative
`originals_dir` follows `export_dir` there. A fresh HOME
alone does not redirect the absolute Windows backup folder. To isolate
telemetry's own cache too, set `OC_TELEMETRY_DIR` before the process imports it.

## Marks in the Library

Every mark is written when it is set, not by the sweep. Under
`<library_dir>/app-marks/`, the loader's `mark_path(name)` and `mark_lock(name)`
select these files and WSL locks (lock paths are relative to `lock_dir`):

| Mark | Library file | WSL lock |
|---|---|---|
| ★, Keep and retained entries | `session-pins.json` | `session-pins.json.lock` |
| 📌 visual pins | `sidebar-showcase.json` | `sidebar-showcase.json.lock` |
| 🔖 program bookmarks | `program-bookmarks.json` | `program-bookmarks.json.lock` |
| Session notes | `session-notes.json` | `session-notes.json.lock` |
| Display names | `session-names.json` | `session-names.json.lock` |
| Saved first messages | `first-messages.json` | `first-messages.json.lock` |
| View's recent roots | `view-roots.json` | `view-roots.json.lock` |
| Program card projections | `program-cards/<CORE>.json` | `program-cards/<CORE>.lock` |
| Seal ledger | `program-seals.jsonl` | `program-seals.jsonl.lock` |
| Rounds read/unread (`/api/marks/round-reads`) | `round-reads/<sha256 of session key>.json`, `round-reads/since.json` | `round-reads/<sha256>.lock`, `round-reads/since.lock` |
| View's saved views (`/api/marks/view-saved`) | `view-saved.json` | `view-saved.json.lock` |

`round-reads/` holds only the reads Dan set himself, one file per conversation keyed by each round's reply
item key (so live and 📦 History share them), `read: false` included; `since.json` is the baseline written once
by the first request, before which a round counts as read. Only `<64 hex>.json` names are conversation files.
`view-saved.json` is the marks layer's first single-document kind (`mark_document.py`): `{schemaVersion, kind, entries}`,
one frozen trail, cursor and note per View root keyed `view:<root key>`, written only when Dan saves, notes or unstars.

Mutations read fresh under their WSL flock. An unreadable file fails the change
with its bytes unchanged; an unparseable or empty JSON file is copied aside as
`<name>.unreadable-<UTC stamp>`, then the change proceeds from empty (a failed
copy is reported without blocking). Documents publish by same-folder temp,
fsync, replace and read-back; the seal ledger appends one fsynced line under its
lock. E: mode bits are not asserted. Locks are 0600 in 0700 WSL folders. The ☆
store stays in `item-favorites/`, with `<lock_dir>/item-favorites.lock`.

The ★ document carries
`lineage: {"from": "cutover" | "fresh-start", "at": <epoch seconds>}`
through every write. Only the cut-over stamps it. A store created
from absent or rewritten after an unparseable read has no lineage, so R4 holds
every program. R4 cannot detect a lineaged but stale copy (backup freshness is
Dan's) or stars Dan removed himself.

**Cut-over, run by the Conductor at U4's merge:**

0. Wait until `pgrep -af 'oc_history.py|oc_starred.py|oc_seal.py' | grep -v -e pgrep -e 'grep -v'` prints nothing.
1. Fast-forward `main` and push; in that same shell command line run `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh marks cutover --no-lineage`. This merges without stamping lineage, keeping trimming held.
2. Run `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh restart` in the background and let it finish.
3. Run `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh marks cutover`. It merges intervening old-pane writes and stamps `{"from": "cutover", "at": <epoch seconds>}`; R4 then trusts the store.

`oc.sh marks cutover [--no-lineage | --fresh-start] [--from-state DIR]` requires
an existing `library_dir`. It reads the old WSL layout under `--from-state`
(default `~/.local/state/opencode-companion`), never modifies those files, and
holds `<lock_dir>/marks-cutover/cutover.lock`; `base/` and `runs.jsonl` live there
too. Each store merges under its own lock against its recorded base; one side's
change wins over the other's unchanged value. Conflicts keep the Library value
if present, otherwise WSL's, and are reported; cards also keep the later non-null
`resumed_at` and are never deleted. The ledger is a stable append-only merge.
The run prints a summary per store and ends with
`old WSL files: read only, not modified`. Exit 0 means merged or no source, 1 a store/run-ledger error,
2 could not start or refused flags. A publication failure names the step reached
(for example `Library published; base not advanced`); other stores continue,
the run exits 1, and a re-run converges. Unchanged re-runs publish nothing.

**On a new machine, never run the plain cut-over.** Copy the Library, including
`app-marks/`, before the first `start.sh`; marks open there and fresh WSL locks
are created on first use. History rebuilds from its images, not from the marks.
Only for a machine that never had a ★ store, `oc.sh marks cutover --fresh-start`
reads no WSL source and stamps `{"from": "fresh-start", "at": <epoch seconds>}`,
creating `{schemaVersion: 1, pins: {}}` if absent and keeping existing entries.
An already-lineaged store is unchanged; an unreadable or unparseable store exits
1 without a write. `--fresh-start` cannot combine with `--no-lineage` or
`--from-state` (exit 2). It is never for a store rewritten after an unparseable
read: repair its `.unreadable-*` copy by hand and put it back instead.

## Archive, witnesses and verification

The schema has `meta`, `sessions`, `bodies`, and `units`. A unit is a whole
program, or a freestanding conversation and its source-level descendants.
Session keys are `claude:cc-<canonical uuid>`,
`claude:cc-<parent uuid>/agent-<id>`, and `opencode:<session id>`.
Session metadata, its zlib-level-6 JSON body, and its aggregate unit commit in
one transaction. A changed attribution also removes the old aggregate if its
last member left, in that same transaction. Under that transaction the writer
rereads the stored row and writes nothing when it is trimmed (`pruned_at` set:
the stored copy is the only one left), when a record-only capture would replace
a conversation already captured from its transcript, or when an overlapping
run's capture is **older** than the stored one of the same source (L-35): a
transcript with the same inode and fewer bytes or an older `mtime_ns`; an
OpenCode capture with an older `time_updated`, or at the same `time_updated`
fewer messages or an older idle marker (a newer `time_updated` with fewer
messages is a revert, and is taken). A Claude conversation the host has
forgotten (its record carries `archived`, pending or complete) is never
captured again: a file at its old path is a re-created fragment.
Metadata retains names, source records, costs/tokens, models,
effort, telemetry and seals. Archive columns use epoch milliseconds; the
live-compatible `turn_facts_json` uses seconds and the existing `TurnLedger`
summary shape (which excludes a native fork's copied base from its own facts).
If neither records nor host supply a clock, `created_at` and `last_at` use the source file's `st_mtime_ns // 1_000_000` at archive time, not a zero sentinel; a subagent never borrows its parent's host clock. A changed witness republishes both old and new periods, including an old period now empty.

Bodies are dense source-order turns (`seq`, `role`, `ts`, `text`, then optional
`id`, then assistant `tools`, `model`, `effort`, or user `origin`, then optional
`end`); each tool stub is `name`, `status`, `preview` (≤120 characters), `child`,
then optional `id`.
Archive version 2 adds the two `id`s, the native identities the ☆ item keys are
built from (`transcription-pane/item_keys.py`): a Claude assistant turn's provider
message id (the one its split records are coalesced by), a Claude user turn's
record uuid, an OpenCode turn's `msg_…` id; a stub's `toolu_…` or `prt_…` (an
OpenCode part id only when unique in its message). An id is written only when the
source has one, so History offers a ☆ only on turns and calls archived with ids.

Archive version 3 keeps what version 2 dropped:

- **Claude messages delivered into a running turn** (a transcript's
  `queued_command` attachments): Dan's message sent while the Manager was busy, a
  Manager's steer to a busy Conductor, a coordinator's message to its subagent and
  a queued task notification. Each is a user turn whose `id` is the input's own
  uuid (`source_uuid`, the id the host's live rows star it by) and whose `origin`
  says what the transcript tells: `queued` (a prompt sent mid-turn; on a Manager,
  Dan's), `steer` (it opens with one of `oc_steer`'s heads: `Dan rules:` /
  `Dan writes:`, `Manager-Session-NNN writes:`, `Conductor -NNN of [ap:P] writes:`,
  `worker on [ap:S] writes:` …, or the older `asks` of earlier messages,
  `oc_claude_view.STEER_HEAD`),
  `relay` (the transcript names another origin, e.g. a coordinator) or
  `task-notification`. Other attachments stay dropped. Every turn version 2 kept
  keeps its `id`; later turns' `seq` moves on by the turns inserted before them.
- **OpenCode's end-of-turn marker:** each `idle` message sets `end` (its outcome,
  e.g. `succeeded`; `unknown` when it has none) on the last turn kept before it.
- **OpenCode notices** (`synthetic` messages: a background command or a subagent
  finished, a resumed interrupt): a user turn of `origin: synthetic` holding only
  the notice's opening tag, at most 1,000 characters (`notice_label`), never its
  output. `system`, `skill`, `compaction` and switch messages stay dropped.

Older bodies stay valid: `valid_turns`, and so `verified` and `rebuild`, accept
version 1 (no ids), 2 and 3; a bump only makes the next archive run copy every
still-readable conversation again, once (its cheap stat/clock pre-test matches the
current version only), through the writer's usual protections. A conversation
whose source is gone keeps its older body. Run that copy deliberately, at a quiet
time and before trimming is ever switched on (a trimmed conversation cannot be
copied again): `oc.sh history archive --all` reads every Claude transcript and
every OpenCode message list once, then publishes every month's backup again. The
pane's History reader draws a mid-turn message as a user row (`originKind` its
origin), a notice as the live OpenCode notice row (kind `synthetic`), and passes
`end` on as the row's `turnEnd`, never as a receipt row. The shared rounds map
uses that marker as OpenCode's exact boundary; bodies without it use the
reply-without-tool-call heuristic. Claude History uses that heuristic, also
closing an unfinished run at the next user or task turn. All History rounds are
seen, none under way; their ☆ is the existing native-id message or final-reply
item star, not a new round key. Restart the pane's server before that copy, so
its reader is the version-3 one. The SHA-256 is of the
**uncompressed** compact UTF-8 JSON, not the compressed bytes. Unparsable lines
and unknown record types are counted in `notes_json`; readable content is still
archived. An incomplete last JSONL record waits until a later run.

The transcript witness includes inode, size, mtime_ns and last parseable record
UUID. A launch without a transcript uses generation, state and the host's
recency stamp. OpenCode uses the message count plus `time.updated` and
`time.idle` from info read before the messages. A turn-ending idle marker thus
invalidates an archive taken mid-turn even if `updated` did not advance.
OpenCode `last_at` is `max(updated, idle)`.

An equal witness at the current archive version writes **nothing** for that
session, including its body and unit. The sweep's cheap stat/clock pre-test
does not read unchanged histories or telemetry. Ledger-only seal changes are
separate unit changes and republish all the unit's member months.

`verified(key)` in `oc_history.py` is the single V1–V3 gate for `verify`, dry
runs and the trim executor:

1. The row/body exist; version/codec, decompression, canonical-body hash, turn
   shape/count and absence of unparsable lines all check.
2. The **whole** live witness recomputed now equals the stored witness.
3. The current-grain backup file contains this key with the same witness/hash.

Its fixed reasons are `ok`, `not-archived`, `body-missing`, `body-corrupt`,
`body-incomplete`, `version-unknown`, `witness-changed`, `source-gone`,
`export-missing`, `export-stale`. A source already gone is still readable in
History, but reports `source-gone`, not permission to trim anything else.

## Backup format and rebuilding

A session belongs to the UTC month of its `created_at`. At year grain the
filename is `session-history-YYYY.jsonl.gz`; changing grain leaves existing
files in place and the next run creates the new grain's missing files.
Each gzip UTF-8 JSON-lines image contains:

1. A `type: "header"` line with `archive: {format:
   "session-history-archive", format_version: 1, name: "Session history PERIOD",
   exported_at: "…Z"}`, `schema_version`, `archive_version`, `month` (the month
   **or year** label), session/unit counts, and `through` in epoch ms.
2. A `type: "unit"` line with every unit column for each unit with a member in
   the period. A unit spanning periods appears in several files.
3. A `type: "session"` line with every session column and its decoded body under
   `turns` (an array; rebuilding recovers the row's turn count from its length).
4. After a session written since the launch-stamp program, a `type: "facts"` line (`key`, `version`,
   `sha256`, `facts`): its **compact copy's telemetry rows**, `{stamp, turns, tool_calls}` in the usage
   ledger's `turns` / `tool_calls` shape with epoch-ms clocks (whole tool inputs, start and end, background
   run and notice, tt0.4 class, what a wait waits on, edited paths, exit; each turn's send kind, sender and leg). The archive keeps
   them in the `facts` side table, written in the session's own transaction; `valid_turns`,
   `archive_version` and the trim gate do not read them, an older backup simply has none, and the usage
   ledger rebuilds its rows from them alone (`usage_db backfill`; docs/usage-db.md).
   Sessions archived before the facts table get theirs from `history facts --backfill` (the live source while
   its witness still matches, else the full original; never replacing a copy; a few sessions per write
   transaction); each period it touches is marked stale (`export_stale_periods`) so the next export writes it.

`through` is the newest `archived_at`/`pruned_at` among that period's sessions
and units. Every writer run replaces any missing or older-through image as a
whole, from one read transaction: a temp file in the same directory, gzip
closed, file fsynced, then `os.replace`. Thus the next run heals a process killed
after committing archive rows but before publishing, or an older overlapping
publication. There is no confirmation or default dry run.

To rebuild from the Windows backups alone, into a new working archive:

```sh
bash scripts/oc.sh history rebuild \
  --from-exports /mnt/e/__daniel347x/__Files/ManagerLibrary/history \
  --to /path/to/restored/archive.sqlite3
```

Rebuild uses no live source or telemetry. It verifies each body's canonical
uncompressed hash, retains the newest session image and the unit image with
greatest `archived_at` (with the facts line that followed that session image, hash-checked), initializes
the required meta keys, and publishes the completed database to `--to`. Session/unit rows and body hashes are restorable
from these files alone; sweep/export meta timestamps are local run metadata.

## Full originals

History keeps the reduced copy. The trim also keeps, before it deletes a
conversation, **everything that deletion removes**, compressed, in
`originals_dir` (default `export_dir/full-originals`, so on E: and in Dan's
drive backup). One gzip tar per conversation, filed by the UTC month of its
`created_at`:

- `full-originals/YYYY-MM/opencode-ses_….tar.gz`: `session.json` (the session
  info) and `messages.json` (every message with its parts), fresh unfiltered
  GETs whose witness must equal the verified stored one.
- `full-originals/YYYY-MM/claude-cc-<uuid>.tar.gz`: the transcript
  (`projects/<project>/<uuid>.jsonl`), its folder (`projects/<project>/<uuid>/`:
  subagents and their `.meta.json`), the host run folder `forget` also removes
  (`run/<uuid>/gNNNNNN/`: `prompt.md`, `launch.json`, settings, the raw
  stdout/stderr/stdin streams; none when that folder was already gone at the
  trim), and `host-record.json` (the host's `state`
  record). Transcripts must still match their stored witnesses; a subagent
  transcript the archive lacks keeps the conversation live. The host's derived
  database rows are not copied or rebuilt from those raw streams. After a
  restore, earlier turns come from the transcript and History; the host's row
  view starts again with the next generation.
- `full-originals/YYYY-MM/antigravity-agy-<uuid>.tar.gz`: the execution's run
  folder (`run/<uuid>/`: every generation and workspace), its native Antigravity
  conversation files (`native/conversations/<conversationId>.db` with any `-wal`
   and `-shm`, `native/brain/<conversationId>/`, and
   `native/annotations/<conversationId>.pbtxt`; omitted when the execution
  never got a `native_session_id`), `agy-meta.json` (the execution's identity,
  run folder, cwd and labels) and `native-index.json`, which copies the
  conversation's summary, parent and full-text chunk rows through a read-only
  committed SQLite snapshot, WAL included, plus its metadata-cache entry.
  Restore writes no index row.
   SQLite BLOB values, including `raw_summary`, are lossless `{"$bytes":"<base64>"}` values.
   A format-1 original written before this layout — `agy-records.json`,
   `agy-events.json` and `agy-cut.json` read from the host under one consistent
   cut — stays readable and file-restorable; those members are never written again.
- `full-originals/YYYY-MM/antigravity-native-<UUID>.tar.gz`: an unnamed
  conversation's own files and `native-index.json`. Aside originals are named
  `antigravity-aside-<UUID>-<boot id>-<folder number>-<free number>.tar.gz`;
  their members retain each file's whole path under the parked root.
- Every file carries `manifest.json`: key, backend, program, title,
  `created_at`, `written_at`, the stored witnesses, and each member's source,
  size and SHA-256. A Neon execution original is format 2; every other original
  is format 1, and format 1 Neon originals stay readable.

Each file is written to a temp file in its month folder, fsynced, atomically
replaced, then read back member by member against the SHA-256 of what was
read; a failed file is removed. Writing again (a retried action) replaces it
whole. A later sweep removes only hidden `.*.tmp` files older than a day in the
originals' month folders, including files left by a killed publication.
JSON is written with ASCII escapes, so lone UTF-16 code units in cropped
tool output survive exactly. `history status` counts them (`originals`,
`originals_bytes`). `rebuild`, `status`'s export count, `export` and the V3 index
read only top-level `session-history-*` files and never see this subfolder.

Agents read these copies without restoring anything: `oc.sh peek` and
`oc.sh search` read the live conversation first, fall back to History's reduced
copy when it is gone or unreadable, and `--original` tries the verified full
original before History whenever the live copy cannot be read; `oc.sh ask`
refuses a target whose live copy is gone before sending, re-reads a `--wait-on`
answer from History by the native question id, and names the copy behind every
answer. Every session block and search summary names the copy it read — `live`,
`History` or `full original`, with the reason when an earlier copy was
unavailable — and the History line says what that copy lacks: no thinking or
tool outputs, tool inputs only as 120-character previews.

To bring a trimmed conversation back as live, with its native ids:

```sh
bash scripts/oc.sh history restore opencode:ses_ID
bash scripts/oc.sh history restore claude:cc-UUID
bash scripts/oc.sh history restore antigravity:agy-UUID
```

Use the key shown in 📦 History (bare `ses_ID`, `cc-UUID` and `agy-UUID` also work). A Claude
subagent key restores its main original, including all its subagents. OpenCode
restores missing ancestors first, then the selected session and its descendants,
through OpenCode's own import route. Claude restores the transcript, its folder
and the host run files, then asks the host's `reinstate` verb to lift the tombstone
or insert the original record. Neon restores its run folder (rebased under
`<state_root>/antigravity/<uuid>`) and native conversation files under
`~/.gemini/antigravity-cli/` without replacing existing files, and reports
`readable, not resumable: native and run-folder files restored on disk; host rows
are not reinstated` — the forgotten tombstone stays, but the host's rows are not
reinstated, so its turns read from History and the original and new work starts
in a fresh seat.
Nothing is launched and no login is copied.

`history restore antigravity-native:UUID` restores an unnamed conversation through
the host's `restore_native` verb. Its first call carries the native witness; the
host returns the restore id and `prior`, and holds the conversation as `restoring`
before History writes a file. History writes native files only for `prior: removed`,
from archive bytes through `antigravity-restoring/<restore id>/`, by a hard link
that replaces nothing. For `released` or `none`, it only compares the standing
native files, stopping with `conflict` if they differ. The commit carries that
restore id. An interrupted restore is the host's rollback, not a second History
deleter. No restore opens a parked file or modifies the original.

A Claude original without its run folder (the folder was already gone when the
conversation was trimmed) restores too: the transcript and its folder come back
and the record is reinstated without a run folder, as the host already holds
such records. Its outcome line says what that leaves: the conversation reads as
live and is there for a native `claude --resume UUID` from its cwd, but the host
cannot resume or fork it, since its launch prompt (`prompt.md`) went with the
run folder; new work goes to a fresh seat.

The command reads and verifies the original without changing it. Existing files
and sessions are compared, never overwritten (a transcript that has grown from
the original is accepted). After verifying a conversation back as live (Claude,
OpenCode or an unnamed Neon conversation), it clears History's trim mark for
exactly those keys and republishes their backup images, so the normal archiver
follows later turns under the same keys; a Neon execution restore clears nothing
because the host rows stay forgotten. No mark store is touched. A re-run verifies
what is already back and completes an interruption; after completion it reports
`already restored` without changing conversation data, History rows or images.
Each conversation has one plain outcome line and
one log entry; a compact JSON result follows. Exit 0 means every conversation is
restored/already restored, 1 means an incomplete outcome, 2 a usage error. There
is no confirmation, preparatory step or extra flag.

If the host lacks `reinstate`, the files are back for native `claude --resume
UUID` from the original cwd, but the host needs the Manager's guarded restart;
run the same command afterwards. A pending `forget` writes nothing: run it again
when the host has finished removing the files. A conflict leaves existing data
alone. A verified hand restore keeps that conversation live through later
automatic sweeps, even in a sealed program. Explicit `history prune` may still
trim it; restoring does not unseal or star the program.

The unattended round trip uses `scripts/history_restore_proof.py`, a real
scratch OpenCode server, host and rebuilt History, with no credentials or live
restore (`--claude-only` runs the Claude path alone; a Claude original without
its run folder is checked for no prompt and, after a host restart,
`session_directory_missing`). The final native Claude continuation check is
Dan's, after the guarded host restart: restore a key, then `claude --resume
UUID` from its cwd.
