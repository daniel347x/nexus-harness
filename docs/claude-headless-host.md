# Persistent Claude host — transport, supervision and native controls

This is a private local owner of the **official Linux Claude Code CLI**, not an inference proxy,
terminal driver, pane server or replacement OpenCode client. Claude handles subscription login,
inference, native tools/retries and transcripts. The host adds **no execution/control/initialize
deadline**. It neither purchases usage nor logs in/upgrades. It adds one journaled recovery
`continue` only after an explicit terminal capacity error or proved missing-result process
exit, plus a distinct same-conversation [sign-in expiry handoff](#stored-login-expiry-exact-generation-handoff).
It never continues during native retries, because of silence or after a usage-limit lockout
([halt](#usage-limit-lockout-halted-never-resumed-automatically)). The pane provides viewing and Manager Send
independently of the host's lifetime. Seats are started
by the oc_* scripts through `scripts/oc_claude.py` ([Seats](#seats-through-the-oc_-scripts)).

## Choose the operation

| What changed | What to do |
|---|---|
| Host Python code | `bash scripts/oc.sh claude_restart --warm`; no quiet window or Manager end-turn wait. |
| [Agent command memory cap](command-memory-cap.md) | Install once and warm-replace the host. Only new native processes (fresh launch, fork or same-conversation resume) pick up the shell adapter; warm adoption keeps existing environments. |
| Claude Code binary | No host restart. Future processes use the selected binary; the automatic stdio probe selects channels or pipe fallback. Running processes keep theirs. |
| Prompt, settings, role or MCP launch snapshot | Use a new process. Warm adoption preserves existing snapshots; same-UUID resume also preserves its stored snapshot. A fresh conversation takes today's prompt/profile. |
| Move every process to one account or launch snapshot | The default guarded restart with `--close-idle`: with `--account LABEL` for another login (the current Manager is notified), or plain with `--resume UUID` / `--launch-manager …`. |
| Roll back to code without the channel reader | Guarded restart while the working host can still close its native processes. |

Every host start, including after a crash, attempts adoption automatically. A passing credential-free
per-binary probe enables future channel launches; a failed check warns and launches on pipes, never
refuses work. Detected disk-full channel failures release automatically when space returns. A live
session the host cannot read waits for a compatible host, or can be ended with `kill <exact pid>`;
see [Adoption](#adoption-at-every-host-start). Required client calls wait for the host gap; read-only
observers report UNKNOWN. An adopted Manager retains its process and account and receives no new turn.

OpenCode is separate: [`--activate`, OpenCode `--warm`, the guarded restart and proxy-only restart](server-lifecycle.md)
have different effects. An OpenCode binary/service-environment/fetch-wrapper change still needs an
OpenCode process restart; none of those commands replaces the Claude host.

## Start explicitly, independently of the pane

From WSL (stdlib Python only):

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start
printf '{}' | bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh call health
```

`start` acquires the existing root `host.lock` **before Popen** and passes that same open lock FD
to `serve`; the child adopts it before Store open/reconstruction and holds it for its lifetime.
The launcher closes its own copy without unlocking the child's. It reports `start_requested`,
**not readiness**, with operation/start-attempt identity and the private receipt location.
Before reconstruction the child atomically writes `host-start-receipt.json` (root/socket,
PID/start/boot witness, selected account observation, initializing); it advances to bound and
ready, or retains a terminal initialization error when possible. These timestamps are diagnostic,
never a lease/TTL. A failed optional receipt update never kills usable service. Socket binding
still follows reconstruction. After binding an asynchronous probe of the **ordinary endpoint**
health/list calls the same factual ready finalizer as the restart coordinator; merely binding
is not health confirmation. Duplicate hosts cannot compete. For foreground operation use `serve`. Reloading a browser, closing
a client or restarting the pane does not close CLI stdin. Nothing starts at boot or on history browsing.

Detached `start` appends stdout/errors and flushed, timestamped `initializing` / `bound` phase
lines to `<state>/service.log`; the bound line includes the retained startup timings. Ordinary
starts need not publish `ready` (that finalizer belongs to a recorded restart operation).
`start_after_reboot.sh` observes health for at most 90 seconds, with progress and bounded read-only
probes. A matching live PID/start/boot witness means **still starting**, not failure; an exited
requested process or its matching initialization error means **failed to start**. Unknown evidence
stays unconfirmed. The observation never stops the host or blocks the remaining recovery steps:
on expiry it continues and points to `service.log` and `host-start-receipt.json`.

Defaults:

* IPC: `/tmp/opencode/cc-<unix-uid>/host.sock` (private 0700 parent/0600 socket; same-UID peer check).
* State: `~/.local/state/opencode-companion/claude-headless/` (0700).
* Index/projections/receipts: `host.sqlite3`, FULL-synchronous WAL, private 0600; everything one native
  read produces is one transaction ([Durability](#durability-feed-and-next-unit-seams)).
* Native run: `<state>/<native-uuid>/g000001/`, then increasing generations on explicit resume.
  `stdout.bin`, `stderr.bin`, `stdin.bin` are append-only exact bytes; `launch.json` is secret-safe;
  `prompt.md`, `settings.json`, `mcp.json` are private immutable-per-run snapshots.
* `host.lock` plus `<uuid>/owner.lock`: exclusive `flock`; the native child inherits its UUID lock.
  Records include PID + Linux start ticks + boot ID. Restart and the periodic orphan recheck reconcile witnesses/locks, expose
  lost live/held owners as `ownership_unknown`, and indexes retained but previously unindexed pipe bytes
  and stdin intents as `raw_reconciliation_gap`. Channel output belongs to the normal parser, never a gap row,
  and a live channel generation is taken over rather than reconciled ([Adoption](#adoption-at-every-host-start)).
  Neither permits a second writer or semantic replay. A proved gone
  initialized owner with a missing result can resume the same UUID after its durable recovery claim, and so can
  one that lost a background job or a queued wake ([proved loss](#proved-loss-one-classifier)).
  Startup and the recheck take one record at a time: a pruned `<uuid>/` directory marks that record
  `session_directory_missing` (owner gone once its witness is; never resumed, its scheduled recovery
  cancelled, an unfinished input escalated for `release_input`), and a record that cannot be
   reconstructed is marked `reconstruction_error`. Each walked record's gaps, receipts, incidents,
   schedules and final record commit once in one `Store.batch`; a failure rolls back only that record,
   then its failure mark is recorded outside the rolled-back batch. Neither stops the host from starting.
   Startup walks only what can still change: it skips a finished record as it skips a tombstone
   (`Host.finished_at_start`): owner proved gone; no pending input or recovery (the receipts and recoveries
   tables read once, `Host.unsettled_at_start`); no armed watch on it; no retry/background/wake marker, open
   turn, open usage-limit halt, unconfirmed sign-in hint, unindexed or unparseable evidence or earlier
   reconstruction failure; a missing directory already marked. Reconstruction would leave such a record
   unchanged. If those tables cannot be read, or the start follows an older writer (its stream-end cache was
   dropped), every record is walked.

Operator-only test overrides: `--socket-path /short/private/host.sock --state-root /private/state`
go **before** `start`, `serve` or `call`. Use one canonical state root in normal operation. These
path/CWD/argv choices must not be exposed directly to a browser. Native transcripts remain under
Claude's normal `~/.claude/projects/`; `native_transcript_path_expected` is a prediction, not a verified
artifact or authority to send. Never pass `cc-UUID` through OpenCode's fuzzy `ses_` resolver.

### Kernel-channel transport

Before every fresh launch, fork or same-UUID resume, the host compares the installed CLI's
**binary identity** (resolved target, size and modification time), never its version string. At
the first launch in a host, and whenever that identity changes, it automatically checks FIFO/file
stdio on an isolated scratch home: no login, no user message, no tools or MCP, and therefore no
model call or quota. The check uses the same channel spawner, requires correlated initialize,
get_settings and end_session replies plus process exit, and removes its own files/process. Its
60-second budget bounds only this side check, not the launched session's work.

A passing verdict selects channels. Failure, timeout or an unavailable check selects today's
pipes **without refusing launch**. The verdict is held in memory for that binary identity; a new
host proves again. No version pin, allowlist, persistent proof key, background probe or human step.
`health.stdio_proof` exposes the current verdict/reason/identity. A failed identity gets one
existing incident addressed to Dan; that alert is not a launch or recovery gate. Each fallback
generation keeps `channels_off_reason`, which `oc.sh claude` and `oc.sh seat` info/wait disclose
in one line: warm reboot is unavailable for that generation and a host restart interrupts it.
Wait prints that line once per watch, not every polling lap.

The lane is fixed for a generation: a later verdict changes future launches only and never ends
or relabels an existing channels process. Argv, environment, cwd, model, account and permission
policy do not depend on the lane. A channel preparation failure **before** spawn also takes pipes;
a possible child is never replaced by a fallback launch. Synthetic hosts with a test builder or
auth check skip the real probe and keep pipes, unless handed the existing internal
`Host(stdio_proof={"ok": true})` injection; neither is an operator setting or command-line switch.

A channel generation carries `channels: 1`. In its private run directory, fd 0 is `stdin.fifo`
(0600), opened **O_RDWR by the CLI** so disappearance of the host cannot deliver EOF. Its capacity
is raised toward 1 MiB as far as the kernel allows; there is no message-size cap. Fds 1 and 2 are
`stdout.bin` and `stderr.bin`, opened O_APPEND. The directory is synced before plain
`subprocess.Popen`, with a new OS session and the same inherited UUID lock. There is deliberately
no asyncio subprocess transport: its cleanup would kill a live child.

The CLI owns output growth, even with no host. The host never appends channel output. One shared
50 ms tick checks all resident channel readers and wakes only those with bytes, a read error or
proved process exit. There is no timer per session. Complete frames are fsynced and projected by
the ordinary stdout loop; a partial frame, including a split UTF-8 character, stays unindexed.
`stream_ends(stdout)` is the committed frame boundary, and stderr is checkpointed by byte extent.
Readers start there, not at file size. Channel stdout/stderr never acquire reconciliation-gap or
resync-fragment rows. A short file is protocol attention, never a new parse origin.

Stdin uses asyncio's nonblocking write-pipe transport. A full FIFO, or a frame larger than its
capacity, waits without blocking other sessions; `stdin_written` still means handed off, not
echoed. All existing `close_input` admission/revocation checks remain. The authorized close point
sends **one journaled `end_session` control**, with one request ID, instead of closing the local
FIFO writer. Success is not exit. pidfd proves process exit; a child is reaped with waitpid, while
an attached non-child records `exit_code: null, exit_code_unknown: true`. That is neither success
nor failure. After exit, readers drain to file end. No output flock or descendant-lifetime process
is needed. A descendant's later bytes stay in that generation's file.

On a storage failure channel readers pause. `clear_infrastructure_error` rewinds them to the
committed checkpoints, so an uncommitted suffix is parsed normally, without skipping bytes or
replaying input. The existing one-second lifecycle tick makes one `statvfs` call on the state
root. At **zero** available bytes it marks live channel sessions infrastructure-error, with
native output loss length unknown. An ENOSPC or SQLite full-disk error noticed by a channel write
or read first carries the same `SpaceExhausted` type. When space returns the tick automatically
journals and releases these typed failures, sets protocol attention and takes one native readback. Freeing
space is the only human step. There is no reserve threshold, launch gate, truncation or rotation.
A fill-and-free wholly between ticks or during a host gap is not detected. The same holds if the
disk cannot persist the flip, the host dies, and space is freed in the gap; a missing native reply
may need a readback or steer. Native transcripts and tools' files are not removed.

SIGTERM stops the listener and new mutating admissions, leaves responses in channel files, and
drains already admitted writer frames and transport buffers for at most 30 seconds. A stuck
writer is named by `host_write_drain_cut`; its exact stdin intent stays retained and is never
replayed. The host then uses **`os._exit(0)`**, not asyncio teardown. It sends no session signal,
interrupt or close because it is leaving. SIGKILL also leaves channel children alive, but can tear
a frame being written beyond the FIFO's free space. That session may then exit on invalid input;
the host never guesses a newline or resends it. Pipe children instead lose their pipes and take
the existing interruption path. A departure leaves the generation for the next host to adopt;
production warm restart also needs client waits and the automatic binary proof installed with it.

The root-search initialize hook uses a **3600-second** native callback budget, retaining its
matcher and callback ID. Readbacks omit `hooks`, preserving registration. This budget belongs to
the generation's launch; a host change cannot retrofit an older process. After an hour without
the host, the CLI reports a hook timeout rather than treating the tool as refused by Dan.

### Adoption at every host start

Every host start adopts: a planned exit and a crash take the same path. A session record carrying
`channels: 1` is the **live-record rule**, what a running generation promises the next host:

* `pid` and `process_witness` name the process, and its fds 0, 1 and 2 are that generation's
  `stdin.fifo`, `stdout.bin` and `stderr.bin`. The next host checks this live against `/proc`;
  nothing about it is stored.
* `stream_ends(stdout)` is a frame boundary: every frame before it is projected and none after it is.
* The session record, the `permissions`, `controls`, `receipts`, `observations` and `recoveries` rows
  and the `context_status` request of a live context child keep their meaning. `stdin.bin` is intent,
  never replay authority.

Additive fields change nothing. **A changed meaning of anything above takes `channels: 2`, and the
reader for 1 stays while a protocol-1 generation can be live.** `scripts/test_claude_live_record.py`
enforces this: it adopts `scripts/fixtures/claude_live_v1/`, a generation written once by the first
channels host at the commit its `WRITER` file names, mid-turn with a pending permission, an
unresolved Workflowy call, a background task and an unparsed suffix ending in a partial frame. Run it
on any change to `host.py`, `store.py`, `supervision.py`, `controls.py` or `workflowy.py`. A red is a
protocol question, never a fixture edit; the fixture is never regenerated.

`adoption.takeover` decides each record from `channels` and the live process, never from `state` or
`owner`, so a record one host could not honour stays adoptable by the next:

| What the host finds | What happens |
|---|---|
| Witness alive, identity holds | **Adopted:** the same PID, UUID, generation, account, binding and snapshots. The record stays as committed; `owner` returns to `host` and `state` is restored. Never `launch` or `resume_snapshot`. |
| Witness gone, UUID lock free | The same session object with exit already known: the normal loop parses to end of file and exit runs the normal path into the classifier. The code is `exit_code: null, exit_code_unknown: true`. A reused PID counts as gone and is never touched. |
| No `channels` (pipes, or from before channels) | Today's reconstruction, then the classifier once exit is proved. Reported as pipe, interrupted, never adopted. A Manager on pipes gets no automatic continue. |
| Unknown `channels`, identity mismatch or an exception, witness alive | `ownership_unknown` and one `adoption_failed` escalation naming the reason and PID. **Nothing else is written:** no gap row, receipt change or cleared marker, no signal, no second writer. This adoption failure is isolated from other sessions. |
| Session row is invalid UTF-8/JSON, or JSON but not an object | Its bytes stay untouched and the row is omitted from inventories. Reconstruction names the UUID once in an escalation to Dan and `health.warm.uncertain`; exact lookup and launch on that UUID still raise. Repairing the row lets a compatible host adopt its live child. No substitute session record is saved. |
| Witness gone, UUID lock held | The same, until the orphan recheck finds the lock free and takes the ended path. |
| Witness gone, lock free, raw missing or shorter than its stream end, or a protocol this host cannot read | `protocol_attention` and the reconcile route: escalated, never an empty-history genesis, never a blind replay. |
| Frozen by an observer retirement (`observation_transition` set, `/proc` state `T`) | Stays out of `host.sessions` for `recover_frozen_retirements`, then the ended path once it exits. Set but not frozen: the transition is cleared, its rows stay as evidence, and it is adopted. |

An undecodable row is not isolated from every later consumer: retained observer-retirement state for
that UUID can still stop startup, a lagging derived-row set can stop backfill, and the guarded
restart's native-absence proof cannot see its omitted child.

**By hand.** A process no host can read does not end by itself: a FIFO child never gets EOF, so an
idle one sits, a busy one runs to its next hook (one hour, then a tool error) or permission (no
limit). This is an interruption, not a loss, and it clears either way: any later host that can read
the record adopts it, so a fixed or rolled-back host recovers the whole fleet at its next start, and
answers its `adoption_failed` escalation; or `kill <exact pid>`, after which the orphan recheck runs
the ended path for a readable record. An undecodable row remains omitted even after its child exits;
its bytes must be repaired before a host can adopt or reconcile it. Nothing retires such a session automatically.

Reconstruction runs before the loop, so sessions are built there and started at the top of
`Host.serve`, before the bind: a client's successful connect still means reconstruction is done.
An adopted session holds no lock fd; the child's inherited flock stays the ownership proof, and the
next launch's `owner_lock` stays the gate. What memory held starts fresh, so context reads as the last
completed call until the next one; a live process's monotonic settled timestamp (`settled_since`, proved
same boot) is restored from its record so an idle session keeps its three-hour settled countdown across
warm restarts (gap work frames still reset it during catch-up, and collection still requires its live
boundary readback). For the rest
of a turn adopted mid-way, the root-search hook treats the folder as unknown: it allows on doubt, and a
result it never saw raises no false flag. A queued write is not restored, and its receipt is never left
`accepted` (clarification 108): each input with `written: false` that was queued (its `stdin_intent` is
journaled, read from the journal when its receipt lacks the cursor: fix ζ leg 6) may have reached the CLI, so it
becomes `uncertain` unless its echo or lifecycle already arrived, as the storage release already marks one whose
`stdin_written` evidence failed (fix ζ leg 4); only one never queued (no intent ever journaled: an admission
killed or failed before it) becomes `withheld`. Nothing is inferred from their order (fix ζ leg 5),
so `withheld` always means nothing was written. None is ever sent: each
stays pending (`release_input`, or the silence observation, brings it to attention), and its echo or a
result still advances it. On a dead generation the exit makes its pending inputs `uncertain`, and one in no
pending set (an inline admission killed before its pending update, never queued) is `withheld`. `oc.sh seat
wait` and `info` report such a pending input as attention naming the release, and `deliver`, `steer` and the
Manager App say it was not, or may not have been, delivered. An owner restored with `infrastructure_error` keeps refusing input, its reader paused
until the release.

Catch-up then runs, in this order. `Send` waits for it through step 2; after that today's gates decide.

1. Read to the current end of stdout through the normal loop: the suffix is parsed once by the
   normal projector, and a partial frame stays unindexed. Rows lag through their usual backfill.
2. Run `permission()` on the exact committed frame of each request the record held. It is idempotent: a
   decided request resends its cached bytes, an undecided one is decided now. Unknown or dialog
   controls keep their escalation. A duplicate answer is harmless to the CLI.
3. One `gap_readback`: `initialize` without hooks, observation only, 30 s at most. It refreshes state and
   task level and redelivers what the CLI still waits on. Adoption does not depend on its answer. A
   process never initialized gets the launch's `initialize` with hooks instead, then its settings
   check; there is no user ignition.
4. A control still pending becomes `uncertain` and leaves the list. A setter, interrupt, `stop_task` or
   `end_session` is **never reissued**; a late reply is consumed under its ID as usual.
5. `restore_setting_gate`, then one `get_settings` if a setter is unresolved or the gate is set, and the
   Workflowy catalog if it was not ready. No model health turn.

`accepted` recoveries stay open for their result and `claimed` ones become `recovery_uncertain`.
`input_closing` stays only if `stdin_closed` is journaled; the close is never reissued. Workflowy calls
rebuild from their permission rows and outcome events, so an unresolved identical reissue recovers the
same key and an unkeyed daemon still cannot turn recover into invoke. The bearer comes from the launch
route, never `/proc`. Nothing here sends user input, an interrupt, `end_session` or a signal because a
host changed: an adopted Manager keeps its process, turn, account, flags, subagents and context helper,
its running tool carries on, and an open Manager turn never holds a restart.

Health `warm` is `{adopted, ended, pipe, uncertain}`, lists of `cc-` IDs found at reconstruction for
this start. It is not a live exit inventory: a process that later exits can remain in `adopted`.
Use its exact `state` and process witness for current ownership and exit facts.

## Exact local client contract (protocol version 1)

Python import: add the repository's `scripts/` to `sys.path`, then:

```python
from claude_headless.client import Client
client = Client()                         # default endpoint
result = client.call("state", execution_id="cc-<native-uuid>")
# In an asyncio pane/server: await client.acall("state", execution_id=...)
```

Use the shared reader for every complete list selection, not a direct single-reply `list`:

```python
from claude_headless.client import list_all, alist_all
records = list_all(client.call)                   # default 14-day window, full records
everything = list_all(client.call, all=True)      # explicitly unwindowed
month = list_all(client.call, window_days=30, summary=True)
program = list_all(client.call, programs=["ABC123"], summary=True)
# records = await alist_all(client.acall, all=True, summary=True)
```

It passes the selection unchanged and opts into the existing `list` method's `paged:true`:
`{records:[...], cursor, has_more}`. It never adds `all:true`: that belongs only to callers
that need all time (including all-time socket listings). Windows and selectors keep their original rules.
The opaque `cursor` is null at the start/end; pass a nonterminal cursor back unchanged. `limit`
is a positive per-page row preference (default 100; malformed values use the default), not a total
record/page cap. Each page fits the **entire success envelope's UTF-8 JSON** within `IPC_LIMIT`;
byte fitting may return fewer rows. One record whose own page cannot fit still fails loudly.
Health advertises `list_paging:1`; without `paged:true` the original array, content and order are unchanged.

Pages walk immutable native UUIDs in ascending order, fenced by the first page's highest UUID,
not mutable activity/state or SQLite replacement order. A continuously present matching record
appears exactly once despite state changes/replacements. A later insertion ahead of the cursor
inside that fence may join the walk once; insertions behind it or beyond the fence wait for the
next enumeration. A window's cutoff uses the first page's clock throughout, so a record cannot age
out between pages. Rows carry their current per-page evidence, not a cached state snapshot. Cursors
bind the host incarnation and query; stale/malformed/foreign cursors fail instead of restarting,
and the shared reader rejects repeated or empty nonterminal continuations. No snapshot registry,
expiry, retry or additional restart gate is introduced.

**Activation compatibility:** a host predating paging ignores the paging parameters and returns its complete
original array. The reader shape-detects that array as the end of the enumeration, with no health
call or second list. Detection is never cached: the same client can read the old host before the
guarded activation restart and the replacement at the same socket afterwards. `Client.call`,
`Client.acall`, `HostConnection.call` and the pane's per-call-deadline adapter share this contract.
An already-running host with the earlier paging implementation also pages windows/selectors;
new scripts work with it immediately. Its window clock advances per page until the next guarded
host restart installs the frozen-cutoff cursor. Scripts' quota/socket/History reads and the pane's
7/30-day, all-time, program and live-summary reads all exhaust this same page reader. Each pane
page retains its own existing observer deadline. Only service-readiness probes deliberately read one page.

Each call opens one private Unix connection, sends an 8-byte unsigned big-endian byte length plus
UTF-8 JSON `{"method":...,"params":{...},"caller":"oc_seat"}`, and receives the same framing with
`{"ok":true,"result":...}` or `{"ok":false,"error":...,"message":...,"code":...,"extra"?:...}` (Contract C §1, amended [ap:S1WYLR]: ordinary failures keep the legacy exception type name and public message alongside a semantic snake_case `code` and optional structured `extra`; `ReaderUnavailable` keeps its exact 3-key `{"ok":false,"error":"ReaderUnavailable","message":...}` wire shape so running older clients keep working, while shared decoders normalize dict-`error`, additive `code`/`extra`, and legacy `ReaderUnavailable` into one canonical `{code, message, extra}` object and map uncoded legacy errors to `operation_failed`). Explicit IPC limit: 64 MiB;
oversize is an error, never a cropped success. Required calls wait through a failed connect before
any request byte is written; observers retain their own budgets and report UNKNOWN during a gap.
There is no replay after a write may have happened. A lost Send response
means **query the same message receipt**, not allocate/repeat another semantic Send. CLI `call METHOD
--file /absolute/private/params.json` reads params from a UTF-8 file (stdin is also supported); avoid
placing private prompt/tool payloads on the shell command line. CLI output is private data too.

The `caller` label ([ap:NQ6Z23] §5.1) matches `^[a-z0-9_.-]{1,32}$`. The shared sync and async
client uses `OC_HOST_CALLER`, otherwise the entry script's stem; the App sends `app`, native hooks
send `hook`, and the context helper sends `context_mcp`. Missing labels count as `(unlabelled)`,
invalid ones as `(invalid)`; a label refuses nothing. Core `health.verbs_by_operation` and
`verbs_by_caller`, and their `health.reader` counterparts, attribute requests separately from the
existing per-method totals. Neon operation keys are `antigravity.<operation>`; unknown operations
count as `antigravity.(other)`. Slow-step records also carry `operation`, `caller` and the peer PID.

| Method | Exact params / result |
|---|---|
| `health` | `{}`, optional `lifecycle_memory?: bool`, `neon_quiet?: bool` → protocol version, host PID/start witness, paths, implemented/pending-unit capabilities (the two fork paths are `seat_fork` and `manager_fork`; `send_only_if_idle`: `send` takes `only_if_idle`; `hold`, `release`, `drain` in `implemented` and `hold`, `release`, `neon_gate`, `drain`, `quota_read` in `antigravity_operations` — `hold` signals that holds, release and decider-taking closes are live), `seat_interface` (1: the fields below that `oc_claude` needs; absent on an older host), `unattended_roles_enabled` (true under D2), `root_search_hook` (the root-search hook's witness by Claude Code version, flagged generations, the guard's extra roots), `warm` (`{adopted, ended, pipe, uncertain}` lists of `cc-` IDs from this start; Adoption above), the four-key `rows_backfill` (`built_through` removed by line E), `agenda: 1`, `lifecycle` (core-computed collector index with no store read: `resident` by class, `past_grace {count, by_class, without_item}`, `causes_open`, `oldest_cause_age_s`, `closes_in_flight`, `close_stuck`, `defunct_children`, `deadlines`, `judged_last_minute`, plus `lifecycle.neon` carrying the start gate record, last-read login account `{identity, label}`, upgrade check, and local-only `validation_required` state), optional worker-thread `lifecycle_memory` (RSS/PSS from `/proc/*/smaps_rollup` per class and past-grace), optional worker-thread `neon_quiet` (machine-wide `/proc` quiet reading via `census.agy_processes`), and additive `load` observations (row debt, loop lag, startup and disk facts; Durable conversation rows below). |
| `launch` | Required `native_uuid` (caller-preallocated canonical UUID), absolute `cwd`, explicit `model`, `effort`, `system_prompt` text. Optional `resume:false`, `role:"worker"` (`Manager`, `conductor`, `worker`, `helper`, `base`), `agent`, `program`, `socket_handle`, `parent`, operator `workflowy_url`, `context_target` (finite fraction in (0,1], immutable on resume), `labels` (seat provenance: at most 32 lowercase identifier keys with string/number/boolean/null values, e.g. title, kind, quick, manager_session, conductor id/n, seat_base; immutable: resume keeps them and refuses different ones). Returns registered `execution_id:"cc-UUID"`, generation, launch/state/provenance record; records also carry `first_launched_at` (kept across resumes) and `last_input_uuid`/`last_input_at` (the newest accepted Send, a recovery `continue` included). Initialize is asynchronous: query `state`/`control_receipt`; no timed wait/abort. Optional `preconditions: {socket_idle?: socket, seats_below?: N}` (contract rev 1 §5; `catalog/launch.py`), judged from cards under the launch lock before any admission or spawn: `LaunchRefused: socket_busy` (a busy non-Manager session on that socket) or `seat_cap` (N or more busy seats of roles worker, helper and base, less Conductor forks by their card's `fork_source: conductor` label: `quota_guard`'s count), naming the blocking ids, nothing written; one the host cannot judge yet is a `ValueError`. Health `launch_preconditions: 1` once it can judge; without `preconditions` a launch is judged as before. |
| `launch` with `resume:true` / `resume` | Host-owned UUID only, old PID/start witness gone and lock acquired. Same current explicit choices/role/CWD and byte-identical stored prompt/settings/role/MCP apart from the re-resolved Workflowy URL token, whose change is journaled; provenance retained. `resume` takes only `execution_id`. Ordinary unsettled inputs stay uncertain; automatic crash continuation explicitly links/supersedes them without calling them completed or replaying their text. |
| `launch` with `fork_from` | A **fork** of the base `fork_from` (`cc-` id): a new session holding the base's whole conversation (`--resume BASE --fork-session --session-id NEW`; the base is untouched), built from the base's stored snapshot (prompt, settings and role policy byte-identical, MCP with only the Workflowy URL migrated; a fork of a Manager also carries the base's stored `agents.json` and recorded `request_env` byte-identically), so its first call reads the base from the prompt cache. The base must be host-owned, have a completed turn and its own turn closed now (`fork_blockers`: not starting, no input awaiting its result, no open turn, no pending recovery, ownership known; an idle live base or an ended one is fine) — except a **Manager base**, admitted only by that Manager's own self-fork: `fork_self_binding` is the context binding of the Manager's live generation (which only its own process tree holds), the call must ask for `role: worker` (a fork is never a second Manager), and the Manager's open turn is the conversation being copied, its transcript on disk standing for a completed turn; a self-fork of any other role refuses (`a fork never forks`). The fork has the base's role and cwd (Claude Code finds the base's transcript by cwd); `system_prompt` may be omitted (the base's is used), given it must equal it; model and effort are the caller's (a level change keeps the cache, a model change writes the base again). Records carry `forked_from`, `fork_base_call` (the base's last completed call when forked) and `fork_first_call` (the fork's own first completed call, the evidence for `oc_seat info`'s HIT/MISS line). A fork has no transcript before its first message: resuming one whose process ended first forks it from its base again (`resume_strategy: re-fork`), never an empty `--session-id` history; after its first turn it resumes its own conversation. A fork's process alone carries the source-alive boundary, frozen at its creation, while the current binary passes `fork_notice.probe` (`docs/claude-headless-manager.md`, *The false "tasks stopped" notice*; health `fork_notice_proof`). Health `seat_fork: 1`; a Manager self-fork also needs `manager_fork: 1`. |
| `reconnect` | Registered Manager only: exact `execution_id`, expected integer `generation`. Per-conversation serialized; reuse a live owner or resume the stored conversation only after the old witness/drains/lock are proved gone. Ten concurrent old-generation requests return one new process/generation. Returns current record, not readiness or a Send; never a message replay. One rule with the pane, `settlement.reconnect_blockers` (plain-words reasons naming the way out): refuses only a live/unknown/unproved owner, an unknown PID identity, a still-alive witness or a recovery already claimed. Once the owner is proved gone, the dead generation's `protocol_attention`, `settings_mismatch`/pending settings and infrastructure markers are released, uncertain inputs are marked `released_by_reconnect` (still uncertain, never replayed, no longer gating Send) and a still-scheduled recovery is cancelled as superseded, all in one `dead_generation_holds_released` incident. Every `state`/`list` record carries `reconnect_policy` so a reader applies exactly this host's rule. |
| `send` | `execution_id`, integer `generation`, caller-preallocated `mid` (canonical message UUID), exact `submitted` nonempty text, exact `original` text. Persists and reads back both texts/hashes before journaling stdin, then returns `accepted` receipt. Same ID/same texts returns the existing receipt without writing again; different text/original refuses. Wrong generation, uninitialized/unconfirmed Max, logging failure or another unsettled input refuses. No invisible input queue. Optional `only_if_idle: true` (a question, `oc_ask`; never with `steer`): under the session's command lock and before any write, the typed refusal `SendBusy` (`busy: ‹reason›: …`: `own_turn`, `pending_input`, `wake_due`, `retry`, or `closing` — "the native frontend is closing; the next input resumes a new generation"; registered background tasks alone never refuse it); accepted, the line carries `priority: "later"` (Claude Code holds it until a running turn ends, then starts it as a turn of its own) and the receipt `only_if_idle`, `priority` and `opened_turn` (null until the input's `started`/`init`/echo frame order shows whether it opened its own turn). Scripts pass it only to a host whose health has `send_only_if_idle`. |
| `steer` | Same params and idempotency as `send`, accepted **while the session's own turn runs**: the ordinary user line (no `priority`, the native default `"next"`), which Claude Code queues and hands to the model at its next tool step in the same turn (if the turn ends first, it starts the next turn). A steer reaches a busy Claude session at its next tool step; one long-running command delays it until that command ends. Only the open-turn refusal is waived, and with it a native API retry inside that turn (Claude Code holds the queued line through the retry; the turn's `last_retry`/`last_rate_limit_info` evidence is kept): generation, ready, stdout EOF, settings and recovery gates all hold (an open escalation is recorded on the receipt, never a refusal), and an ordinary `send` still waits out a retry; a pending permission request is not a blocker. Receipt `kind:"steer"`, `turn_open_at_send`, and two moments: `queued` (native `command_lifecycle queued`) and `delivered` (its exact replay echo, which arrives only when the model receives it; `acknowledged` too). One result may name it beside the input whose turn it joined (`completed`). An interrupt's `cancel_queued` before delivery makes it `cancelled` and releases it; a process that ends first makes it `uncertain`. Never resent: a lost reply is answered from this receipt. `priority:"now"` is deliberately not used (it ends the turn and cancels a pending permission request). |
| `receipt` | `execution_id`, `message_uuid` → exact durable receipt or null. `written`, `acknowledged`, `started`, `completed`, status and result records are separate. Native replay must have both matching UUID and **exact submitted content** to acknowledge. |
| `quota_checks` | `{}` → durable restart/account-switch notice episodes and their exact notification UUID, recipient, deadline and delivery status; read-only inspection, no Send/replay. |
| `quota_check_control` | `episode` (exact retained ID), `action:"defer"|"cancel"`, nonempty `authority` → durable operator status, null due time, original deadline, history and actual admitted receipt. `oc.sh claude_notices list`, `defer EPISODE`, `cancel EPISODE` are the supported operator CLI. Other episodes are unchanged. |
| `observer_inventory`, `observations` | Inventory full executed native Bash inputs into typed timer/session/socket/read-only-poll obligations, with exact owner/backend/generation/task/run/tool-use/raw/process witnesses and immediate ancestry. Task/run and tool-use cursor indexes select the exact raw frames without repeated generation-wide scans; ownership uses cached session records. `observations` reads/reconciles the durable records (optional exact `observation_id`). Display summaries/descriptions never authorize stopping. |
| `stop_task` | Exact `execution_id`, integer `generation`, inventoried `observation_id`, nonempty `authority`. Revalidates the full task incarnation/input/process witness, commits intent, issues at most one native `stop_task` for that run and returns pending. Native empty success is not cancellation; reconcile terminal, later task-level and original-process receipts. Never stops the watched job. |
| `observer_switch_inventory`, `prepare_observer_switch` | Whole-host exact blocker disclosure; prepare takes retained `operation_id`, `requested_account`, `authority`, stages the recovery index and fences new Send admissions only when every owner is settled or observer-only. Genuine work, ambiguous inputs/retries/ownership remain holds. |
| `retire_observer_owner`, `observer_retirement` | Exact switch `operation_id`, `execution_id`, `generation` (retire also requires `authority`). Only an entirely proven observer-only native owner qualifies. Durable intent → freeze its exact native callbacks → drain/revalidate task/process population → exact native shutdown → original observer process exit and durable owner/drain/lock proof. Query retirement after a lost reply; no new stop is issued. |
| `observer_recoveries`, `finish_observer_switch` | Read the independent master/per-program report queue (optional `operation_id`); finish retains actual outcome/receipts and releases the host admission fence. Reports/publication/notice delivery never hold native settlement or switching. |
| `state`, `list` | `state`: `execution_id`, any session at any age; also `last_synthetic_result`, the newest background result (null when none), read from its own row. `list` defaults to the last **two weeks** by newest output/input/generation-start/first-launch time (`LIST_WINDOW_DAYS`, health `list_window_days`), plus live/busy records regardless of age (owner not proved gone, pending input or recovery), records with no timestamp, and tombstones archived inside the window. `all:true` selects everything; `window_days:N` sets another window. Selectors replace the window and union their matches: `execution_ids` exact ids; `programs:[CORE…]` all members (`program` exactly `[ap:CORE]`, else label `program_core`; bracketed cores accepted); `live:true` every not-ended record plus live/busy records (a superset of the pane's live rows). `summary:true` omits `LIST_SUMMARY_OMITS` and marks `summary:true`; `socket` narrows by AP core; `role` (e.g. `Manager`) narrows to that launch role before any row is completed (the Manager App's Manager list: one or two pages, not every windowed record). Unknown/malformed selection values are ignored; callers retain their re-filtering. Every script/pane selection uses `list_all` with these exact params; whole-inventory checks explicitly pass `all=True`. Opt-in `paged:true`, `cursor`, `limit` and `{records,cursor,has_more}` follow the byte-bound contract above; unpaged clients retain the original array. Selection reads `Store.cached_sessions`; only page candidates are copied/completed (at most one extra byte-fit lookahead). Records retain owner/role/provenance/choices/auth, pending IDs, `controls_effective`, setting gate, retry/background tasks, recovery/escalation and silence observations. `ready` means **transport initialized/Max confirmed**, not task acceptance; initial applied-settings readback must also finish before Send. |
| `program_activity` | Read-only `since` (epoch **ms**) → `{programs: [{core, last_at, sessions}], as_of}` from `Store.cached_sessions`, no SQL/decode/record copy. Uses the one `list_program` rule and `list_recency` (seconds → ms). `last_at` is the newest activity of any member; `sessions` counts **all** members, any age. Answers cores whose known `last_at >= since`, newest first, ties by core; undated records alone supply no activity evidence. Missing/malformed `since` means 0. `as_of` is epoch ms on the host clock. No cap or expiry. Feature-detect through health `implemented`; an older host's unknown method falls back to the slow windowed list. |
| `forget` | Exactly one of `execution_ids: ["cc-UUID", …]` or `empty_sid: true`, optional `decider` (`{kind, ref, attested}`; absent defaults to `decider('unknown')`; `oc_history.prune` passes `decider('history', 'trim:<plan id>')`) → immediate `{job, accepted: [ids], skipped: [{id, reason}]}`, then background deletion; `decider` is written onto the tombstone (`archived.decider`). The only session admission test is `settlement.owner_proved_gone`; skip reasons are `unknown`, `not-ended`, `already-archived`. Unknown parameters/malformed selectors are a `ValueError`. No confirmation, ID cap, archive verification or trim-policy decision on the host; the archive-first trim planner owns eligibility. |
| `reinstate` | Exactly `execution_id`, `record` (the full original's `host-record.json`) and `transcript_path` (absolute or null). After `history restore KEY` restores the native files, lifts a completed tombstone or inserts the record minus state-answer overlays. Returns `{reinstated, from:"tombstone"|"record"|"live", run_dir, native_transcript_path_expected}`; a live record is a no-write answer. Pending forget, identity mismatch or a live process holding a tombstone refuses. Preserves all ids, labels and cwd; rebases only run/transcript paths, sets exited/gone and seeds the three current-generation stream ends in the same store batch. No file writes, raw parsing, derived-row rebuild or native launch. |
| `control_receipt` | `execution_id`, `request_id` → durable correlated native/operation receipt; no reply stays pending, setter reply alone is unverified. Interrupt settlement is refreshed from result/task evidence. |
| `mcp_status`, `mcp_reconnect` | Exact `execution_id` + current `generation`; reconnect optionally takes `serverName` (default `workflowy`). Native UUID-correlated controls, no model turn. Query `control_receipt` after a lost IPC response. Reconnect acknowledgement is not restored tools: re-observe `mcp_status.response.response.mcpServers[].tools`. |
| `get_context_usage` | Operator read: exact `execution_id` + current integer `generation`; asks that owned native process for context and applies its role/profile/launch target. Python `await client.context(execution_id,generation)` is the same call. No transcript/catalog/cumulative fallback. |
| `context_status` | Private MCP callback: exact launch `execution_id` + generation capability `binding`, injected by the host, never model-supplied. No other params. Same measurement as `get_context_usage`; invalid/foreign/old-generation capability refuses. |
| `begin_control` | U06 Manager-only nonblocking caller-ID form: `execution_id`, current integer `generation`, canonical caller `request_id`, `operation` (`set_model`, `apply_effort`, `interrupt`) plus the operation's existing params/authority. Durably binds the exact operation/params to that native request UUID; returns pending without awaiting native reply. Same ID/same request returns its receipt, changed request refuses. Detached native reply/readback reconciliation survives observer disconnect; query `control_receipt`, never repeat a lost operation. |
| `permission_receipt` | `execution_id`, `generation`, `request_id` → full original lexical request/input, all reason fields, allow decision and exact response. |
| `replay`, `subscribe` | Optional `execution_id`, opaque `cursor` (null starts at beginning), `limit` (1–500, default100). Bounded metadata page: `events`, next `cursor`, `has_more`, `gap:false`. `subscribe` waits for a nonempty page; client `async for page in client.subscribe(...)` pulls pages. Foreign/ahead cursors refuse visibly. Disconnect cancels only that reader. |
| `raw` | Event `cursor`, optional byte `start:0`, `length:1048576` (max4 MiB). Returns `base64`, `next_start`, `total`, `has_more`. Exact bytes, including malformed UTF-8/newline spelling. Read all slices to reconstruct a large frame. No caller-selected file paths. |
| `raw_frames` | `cursors:[…]`, optional `budget:4194304` (1 byte–4 MiB, clamped). Read-only whole frames, at most 1000 cursors and `budget` raw bytes per call, one open per stream. Returns `{frames:{cursor:{base64,total}}, remaining:[…], skipped:[{cursor,reason}]}`. Continue with `remaining` until empty; it is the unprocessed suffix, never a history cutoff. Skips (`oversize`, `no-raw`, `invalid-cursor`, `foreign-cursor`, `short-read`, `raw-unavailable`) use ordinary paged `raw`, preserving its errors and large-frame support. Health advertises the verb; older hosts keep the per-frame path. |
| `rows` | `execution_id`, optional `scope` (default main for ordinary paging), `from_seq`, `by_origin`, `agent_window`, `incident_offset:0`, `limit:100` (1–500). Read-only durable row page; selectors and continuations below. Every reply includes stored `agent_info: [{generation, call, …stored info fields}]`, never re-derived from frames. In file mode (line R1) the four row verbs' `as_of` is their set's `built_through`, and a trailing `complete` set answers `queued`. |
| `rows_changed` | `execution_id`, optional `scope:"main"`, `since_changed:0`, `after_seq:-1`, `limit:100` (1–500) → rows strictly after `(since_changed,after_seq)`, ordered by `(changed,seq)`, `has_more`, and when more, `next:[changed,seq]` from the last returned row. Pass both coordinates back; a tie group may span pages. |
| `row_witnesses` | `execution_id` → `witnesses`, the whole exact-mirror list of `[kind,scope,uuid,fingerprint]` keys, not bodies or an event replay. |
| `row_diagnostics` | `execution_id`, optional `scope`, `offset:0`, `limit:100` (1–500) → `diagnostics` in projection order, `has_more`, `next_offset` (null at end). An absent scope includes every scope. |
| `tool_snapshot` | `execution_id`, `generation`, `tool_use_id`, optional input `frame_cursor` for ambiguity. Returns scoped final input (`input_raw`, lexical JSON) and model-facing tool-result `block_raw` records paired by tool_use_id. Identity includes execution/generation/event UUID/provider message ID/block index/tool ID/cursor; repeated native event identities are deduplicated in the snapshot, not erased from raw logs. Missing/offload data is not fabricated. Partial stream projection belongs to U05. |
| `close_input` | `execution_id`, `generation`, optional `decider`, `force: false`, `binding` (rejects `authority`, `item` and other unknown keys). Operator action under `command_lock` using `session_card.may_close`: `force: false` keeps operator `close_blockers` (advisory holds waived); `force: true` requires a decider kind other than `unknown`, `collector` or `keeper` (else `ValueError`), skips blockers while still checking ownership, and on an unattached `owner: "unknown"` record with an alive witnessed frontend terminates by witness (an absent frontend is refused `gone`). A verified live `binding` (`CC_CONTEXT_BINDING` / `AGY_CONTEXT_BINDING`) attests the decider to `manager` or `session`. Records `decider` on `record.close.decider` and `input_close_authorized`, queues one `end_session` on channels or EOF on pipes behind the single writer, and hands off to the host-owned `close_task.run` (30 s exit wait, SIGTERM, 10 s, SIGKILL, 10 s, `close_stuck`, census + release checklist). Returns `{status: "input_close_queued", settlement: "not_claimed", decider}` or `SendBusy` with `may_close`'s code (`own_turn`, `pending_input`, `wake_due`, `retry`, `work_unknown`, `schedule`, `schedule_unknown`, `not_ready`, `owner_uncertain`, `closing`, `gone`). Never use this as a silence policy. |
| `hold` | `execution_id`, `class` (`tenure` \| `base` \| `stays`), `ref` (short scalar; `stays` names `item:<n>`), optional `expiry` (future wall time or null), optional `decider` → `{hold, card}` under `command_lock`. Binds the collector only (never refuses an operator or forced close), clears `settled_since`, survives resume across generations, is admitted on `closing` or closed resumable sessions, and refuses `forgotten` tombstones. Unknown class or past expiry raises `ValueError`. |
| `release` | `execution_id`, `ref`, `decider` → `{released, hold?, card}` under `command_lock` (or `{released: false, reason: "no such hold"}`). Stamps `released: {at, decider}` and restarts the settled clock. |
| `drain` | `runtime: "neon"`, `decider` (kind other than `unknown`, `collector` or `keeper`), optional `binding`, `timeout: 30.0` → `{gate, closed, not_settled}` (same verb as `antigravity` `drain`). Closes the Neon start gate first (`reason: "drain"`), saves the outgoing account's quota reading, then closes every settled Neon session through the idle-guarded close task paced at 4 in flight. |
| `release_input` | `execution_id`, nonempty `disposition`, optional `message_uuids` (list) or `recovery_id` (its source inputs); default every unfinished, unreleased input. The general way out of an input no process can answer: an owner proved gone, an input an earlier generation accepted, one the writer never wrote (`withheld`), or a live process natively idle with its turn closed (its result was lost). Each is marked `released_by_operator` (status `uncertain`, never completed, **never replayed**) and stops gating Send/close; one a process may still answer is returned under `held` with the reason (ownership unknown, a draining exit, a running turn), never released. The recovery that covered the released inputs is dispositioned (`resolve_recovery`), escalations that exist only because those inputs never got a result (`recovery_failed`, `startup_failure`, `ownership_unknown`, …) are acknowledged with the same disposition; auth, billing and model alerts stay open. A recovery claimed or sending refuses the call. Returns `released`, `held`, `completed`, `already_released`, `recovery`, `acknowledged_escalations`, `pending_escalations`, `message_replayed:false`; journaled as `input_released`. |
| `clear_infrastructure_error` | `execution_id`, nonempty `disposition`: once storage works again. Journals the clearing first (the probe), counts the bytes drained but not retained and the inputs never written (marked `withheld`), indexes retained-but-unindexed bytes as `raw_reconciliation_gap`, restores the state and resyncs the stdout parser (at a frame boundary it parses on; mid-frame, the rest of that frame is kept as one `raw_resync_fragment`); the record keeps a `retention_gap` and `protocol_attention`, and a live process gets one native readback (fresh session state, redelivered permission requests). Inputs the gap may have answered stay pending for `release_input`; a gap never schedules an automatic `continue` (its exit escalates `reconciliation_uncertain`). A stored record just drops the marker, journaled. Returns the state plus `cleared`. |
| `settle_for_restart` | `execution_id`, `generation`, optional `allow_stop` (bool, default false); the guarded restart's settle for a session whose only operator hold is "native background task level is unknown", under the Send gate. Runs the collector's native readback (`collection.observe_readback`): idle with a fresh empty level → `settled` (nothing closed; the restart then uses `close_input`). Task, running state, new work or another hold → `held`. No answer/snapshot within 30 s or a malformed answer: without `allow_stop` → `refused`; with it, only if the process-tree proof holds (idle, no recorded task, no other hold, no work since the readback, PID witness alive, no descendant but `claude_context_mcp.py`) → one SIGTERM, `stopped` with the proof (`close_reason: restart_process_stop`, no startup-failure incident). Anything else → `refused` with the reason. |

Forgotten sessions remain reachable: one committed record replacement keeps
`state: "exited"`, `owner: "gone"` and adds
`archived: {at: <epoch ms>, key: "claude:cc-UUID", by: "forget"}` plus
`forget_pending: true`. `state`, `list all` and `list execution_ids` keep answering
that tombstone at any age. The default list also shows a newly archived tombstone
for its normal window, without rewriting its historical activity timestamps.
`resume`, `launch resume:true`, a fork from it and `reconnect` refuse with
`archived on ‹UTC date›; its conversation is in 📦 History (‹key›)`.
The way back is `bash scripts/oc.sh history restore claude:cc-UUID`: it verifies
the full original and restores absent files without replacing existing ones,
then calls `reinstate`. A pending forget must finish first. On a host predating
`reinstate`, files return for native resume and the command names the Manager's
guarded restart; run the same command again afterwards. The transcript and
History retain earlier turns; pre-trim derived rows are not rebuilt. Seeded raw
stream ends keep those restored bytes from becoming reconciliation gaps at the
next host start. The next generation starts the host's row view again.

The host uses one background worker and its existing SQLite connection. Each
exact-sid deletion batch commits at most 2,000 rows, checks elapsed work in small
SQL steps (2 ms work budget, 3 ms adaptive transaction target, 20 ms slice ceiling)
and gives pending socket I/O eight zero-delay loop turns before the next batch.
The sid-equality subquery selects a bounded rowid set; the outer delete uses only
primary-key lookups, never a scan of that sid's entire range. It deletes from
`events`, `receipts`, `permissions`, `controls`, `incidents`, `recoveries`,
`results`, `task_inputs`, `rows`, `row_parts`, `row_keys`, `row_diagnostics`, `row_incidents`,
`row_sets` and `stream_ends`, then removes `<state>/<uuid>/`, the recorded transcript and its
sibling `<uuid>/` subagent folder in an executor. Missing paths are already gone.
Only afterwards does one committed record write clear `forget_pending`.
The tombstone is never deleted; no `VACUUM` runs, so the database file keeps its
size and SQLite reuses the freed pages.

`empty_sid: true` uses the same worker for exactly `row_sets`, `rows`, `row_parts`,
`row_keys`, `row_diagnostics` and `row_incidents` with SQL `sid = ''`. It leaves
empty-sid `events`, `incidents`, `quota_checks`, `observations` and
`observer_recoveries` untouched, and removes no files or session records.
Its durable `meta.forget_empty_sid` marker is `started` before admission and
`complete` after deletion; `started` resumes after bind. Its accepted/current ID
is `""`. The Manager runs `bash scripts/oc.sh history junk` once after the guarded
restart; the CLI prints admission and health progress until completion or Ctrl-C.
Stopping that monitor never cancels deletion. An older host gets one line saying
it needs the Manager's restart, with no `forget` call or fallback deletion.

Health advertises `forget` in `implemented` and reports exactly
`forget: {status, queued, current, rows_deleted, done, failed}` from Host attributes:
`queued` and `done` are job counts, `current` is an execution ID, `""` for junk, or null,
`rows_deleted` is the committed row count, and `failed` is a list of `{id, error}`
(exception type). Status is `idle`, `running`, `complete`, `failed` or `interrupted`.
Further calls join the worker, never wait for it. Reconstruction skips tombstones and finished
records without probes (an unmarked finished record gets one directory stat), incidents or record
writes; after the socket binds it resumes
any `forget_pending` work. Shutdown cancels the worker, never waits for deletion
or refuses a restart. Host-code activation uses `--warm`; guarded
mode is needed when the native processes themselves must be replaced.

### U04 controls (exact `execution_id` + current integer `generation` required)

`set_model(model)` and `apply_flag_settings(settings:{effortLevel:LEVEL})` / `apply_effort(effort)`
are settled-turn-boundary operations serialized with Send, for the Manager or for a conductor/worker/helper
whose caller passes a `seat-switch:…` authority (health `seat_settings_switch`; `oc_seat resume` / `oc_steer`
`--model`/`--variant`); a base never switches. Unique native request IDs, authority/intents/replies/readback are durable. A success
response is only `replied`, not applied; subsequent `get_settings.applied` must match both model
and effort. Same-value requests are verified `no_op_applied`. Missing reply stays pending forever;
refused/unsupported/mismatched/uncertain settings keep Send blocked. Initial launch also requires
applied readback before Send. Model switching may invalidate cache; no simulated confirmation dialog
or global-default change. `get_settings()` is read-only and allowed busy, and can reconcile a lost
caller without inventing missing applied evidence.

`interrupt(authority:TEXT,cancel_queued:true,reason?:TEXT)` requires explicit operator/script authority,
is allowed busy, and uses native control, not signals. Native `still_queued`/`cancelled` receipt is
not settlement. Query `control_receipt` again for result/task evidence. U06 `begin_control` returns
at durable issuance, not at applied readback; the existing synchronous script controls remain.
Partial effects are not
rolled back; explicit interrupt never schedules a continue. Control receipts preserve native `status`
separately from operation `state`, `authority_cursor`, requested/readback/effective values,
applied/blocks_send/disclosure, verified generation and interrupt settlement. A lost response means
query receipt/state, not another semantic setter. Seat construction remains separate later work.

### Workflowy readiness and restart-safe calls

Each new native generation checks its own `mcp_status` before any job is delivered. A failed first
Workflowy connection is retried with `mcp_reconnect {serverName:"workflowy"}` in that **same process**,
then status is read again. Only `connected` **with an actual nonempty tools list** sets
`workflowy_ready:true`. A reconnect acknowledgement alone does not. The launch-owned wait keeps
running if a caller disconnects; `send` also waits at its own boundary, covering pane callers.
The generation remains `initializing` until then, so the existing seat/socket busy rules still
see a waiting launch as work in progress, not an idle seat available for a second launch.
There is no model health-probe turn, kill/reseat, new launch refusal or execution deadline.
The oc_* ready watch retains its one-hour observation budget, with nothing sent or stopped when
that watch ends; it prints the current Workflowy state while waiting. Health advertises
`workflowy_readiness:1`; records carry `workflowy_readiness_required`, `workflowy_status` and the
status/reconnect request IDs. Synthetic launch builders with no Workflowy endpoint skip this wait.

For `mcp__workflowy__*` calls the **permission callback is the sole injector**. Before answering it,
the host probes initialize on that generation's exact endpoint (off-loop, same existing bearer,
no tool call) for `_meta["workflowy-nexus/invocation"].protocol:1`, then closes its own probe session.
A daemon that did not advertise it gets the original unkeyed input. An outage waits/retries the
probe without blocking stdout drains. Non-Workflowy tools are unchanged.

The host mints one UUIDv4 invocation ID, `nxi1-…`, for each native tool-use ID in the generation,
and splices `params._nexus:{protocol:1,invocation_id:K,intent:"invoke"}` into the lexical input.
Object params, JSON-object-string params and absent/null params are supported. Other values,
including wide integers, decimal/exponent spelling and string escapes, are never float-round-tripped.
The original input, rewritten input, key and exact permission response live together in the
permission receipt; a replay of the same request ID returns that exact UTF-8 response and key plus its newline,
with no second durable decision. Before redelivery, the observer merges that decision's original tool-use/agent
association, even across the existing generation-cache lookup, without resetting live/newer or resolved calls.
Warm host adoption retains those explicitly redelivered associations and their committed outcomes, not unrelated
calls from old generations; a daemon restart alone is not a native generation change.
The root-search PreToolUse hook stays registered; no second invocation injector is registered.

The host observes native tool results without changing them and rechecks/reconnects the native
transport/catalog after an ambiguous loss or a typed restart refusal. After an ambiguous loss, a
byte-identical reissue in the same generation adopts the unresolved key with `intent:"recover"`, including
another reissue while a recovery is pending. Recovery never starts a missing write. A conclusive answer
(including completed errors, outcome-unknown or conflict) resolves the whole lineage; late ambiguous sibling
results cannot reopen it, so the next intentional identical call gets a new key. A typed `restarting/not_sent`
reissue keeps K with `invoke` and waits `retry_after`. A pre-P4 `forbidden_parameter` naming
`_nexus` proves that request did not run; compatibility is unkeyed only for the same known attempted/probed
instance affinity. That refusal does not identify a replacement peer: a newly advertised capable instance
gets K/intent again, and missing affinity or old boolean-only rows cannot suppress its capability. Concurrent identical calls that
have not lost their answer get distinct keys. Do not relaunch map.refresh to recover a reply.
If a recovery meets an older, incapable daemon (for example after rollback), the host answers
`upstream_outcome_unknown` through the existing permission response instead of dispatching an
unkeyed write. It never converts an uncertain recovery into fresh execution.

This is the model-reissue recovery route, not a claim that a native failed tool result was
transparently replaced. `PostToolUseFailure`'s documented output adds context, not a replacement
result; unknown/conflict and other typed daemon fields are passed to the model unchanged.
The daemon owns durable receipts and single-flight execution; this host is not a second effect
ledger. Installing this readiness/permission code takes a host restart; after the installation
restart, later host-code changes use `--warm`. Launch snapshot and native hook changes require
new native processes; warm adoption does not retrofit them or reconfigure attended Claude Code.

**CLI qualification and adoption.** The real manual/stdio lane was exercised credential-free on
copies of **2.1.300** and **2.1.316** (Linux x64). The candidate's published-manifest SHA-256 is
`fd13c70000fec3f2116dfbcbb6121210b4a29328bf0e46210a59dd594a67d824`.
Both proved failed-first reconnect → actual tools → successful MCP call without a model turn.
A local scripted Anthropic peer (dummy token, no provider inference) exercised permission-input
carriage and MCP hooks. `PostToolUse` can replace successful output; `PostToolUseFailure` exposes
only `additionalContext`, so it cannot replace a failed result. The implementation therefore uses
the model-reissue recovery route above.
For opaque failed results, completion metadata survives in the native diagnostic
`tool_use_result._meta` even though the model-facing block has only error text; the host observes
that diagnostic too, so a completed error receipt resolves K rather than becoming another invocation.

The ≥2.1.307 duplicate-send guard is present in the 2.1.316 binary: it does not retry a
`mayHaveRun` recovery error for an unannotated, non-concurrency-safe tool. The version-distinguishing
fault was **not reproduced on the wire**. A 404 retry was seen on both binaries (refused before
dispatch), while a dropped/truncated mid-call reply made one send and remained waiting for the MCP
timeout. No shorter timeout was installed. This qualification does not claim that the native
closed-stream wait is fixed, or substitute for the program's real daemon/client planned-drain run.
Receipts and exact scope: [ap:USR4MZ], with the lead's source-verified upgrade correction.

Use `bash scripts/claude_version.sh status`, `mark-good [VERSION]` and `rollback [VERSION]` for
binary selection. `mark-good` records an installed binary; it does not install or select one.
A CLI upgrade or rollback alone needs no host restart: new processes take the selected binary,
and the automatic stdio probe checks its identity. Existing processes keep their original binary.
To replace all of them now, use the guarded restart; `--warm` intentionally keeps them.
Keyed never-twice behavior depends on the daemon's receipt protocol, not merely a version number.

### Native measured context (U07)

Every context report carries a separate current `clock` in UTC and America/New_York (EST or EDT),
even when occupancy is unknown. This is the host's wall clock at reporting, not usage `as_of`,
which remains the timestamp of the previous completed model call.

The installed **2.1.299** supports the captured SDK's exact control request:
`{"type":"control_request","request_id":"<unique UUID>","request":{"subtype":"get_context_usage","detail":"summary"}}`.
Its correlated success payload supplies `totalTokens`, `rawMaxTokens`, `maxTokens`, `model`,
`isAutoCompactEnabled`, categories and optional `apiUsage`. **Do not use `totalTokens` as measured
occupancy:** installed CLI `XPn` combines the latest API input count with `ajt`'s locally estimated
tail; before an API it uses per-category counts with an unobservable local-estimate fallback
(`_Zo`/`kZo`/`Zsn`). Full detail does not certify that no fallback happened. The native rounded
percentage and diagnostic categories are likewise not our measurement.

Instead the guard qualifies a **clean completed API boundary**: native `apiUsage` must exactly
match this generation's final `stream_event/message_delta.usage`, followed by `message_stop`,
with no subsequent observed semantic message/partial change. Multi-iteration usage refuses.
Native `totalTokens` must equal that response's measured input+cache-creation+cache-read count;
any difference is an unmeasured tail/category drift and refuses. Occupancy is then the **one
response's measured input + cache creation + cache read + output**, never a sum across turns,
messages, copied history or result.usage/modelUsage aggregates. Output is counted once, not
reserved/subtracted. The pending tool result and future output are not yet included. `summary`
avoids per-category count-API calls; its estimates are diagnostic only, never occupancy.

Window is native `rawMaxTokens`, with `maxTokens` separately disclosed, only when
`autocompactSource:"auto"` proves no configured compaction-window override. Model must match native
applied readback and auto-compaction must explicitly be off. There is no catalog/1M fallback.
Initial/operator reads before any API and same-UUID resume before a new generation API are
**unverified/null**, not fresh copies of old usage. Fresh native inference is never secretly sent
to make a reading available. U09 must refuse an unverified pre-follow-up resume check, not bypass it.

**U07 qualification BLOCKER (2.1.299):** real native MCP execution can publish the tool result
**before** the final `message_delta.usage`/`message_stop`. The provisional assistant block had
output_tokens23, final usage32 only after the context tool returned. Awaiting that final usage
inside the callback would make a dependency cycle; returning a provisional count or `totalTokens`
would violate measured-current-context policy. Three real MCP calls across two UUIDs and a same-UUID
resume therefore correctly returned UNKNOWN/null; one later idle operator boundary measured21635/1M.
Summary category drift also produced unverified idle reads. The stdio/IPC/native-control plumbing
is qualified, **the mandatory no-argument measured tool-time guard is NOT**. Host health explicitly
reports `native_tool_time_context_qualified:false`. That exact native mechanism (a tool-call-safe
current token count with declared provenance and an entitled window) is still absent upstream.
**The different decision has since been taken (D2, 2026-10-15, [ap:0OP1FK]):** every role measures
as the Manager does, the input of the previous completed model call, which is also what
OpenCode's own `context_status` measures. Health therefore reports `unattended_roles_enabled:true`
and the shared runtime text says so; the tool-time qualification above stays false and honest.

Strict per-run `mcp.json` explicitly contains **both** `workflowy` and `context` (stdio,
the host's Python + `scripts/claude_context_mcp.py`). The model-facing tool is
**`mcp__context__context_status`**, schema `{"type":"object","properties":{},"additionalProperties":false}`.
The shared native runtime overlay binds every doctrine reference to bare `context_status` to this
name, called with **no arguments**. No caller session/model/window/threshold lookup is exposed.
The adapter snapshots `CC_CONTEXT_EXECUTION_ID`, `CC_CONTEXT_BINDING`, `CC_CONTEXT_HOST_SOCKET` at
startup. Host-injected random capability is private environment-only; records keep its SHA-256,
not the value. Literal env references keep MCP snapshots immutable on resume, while the capability
rotates each generation: an old adapter cannot read a newly resumed generation, even with the same
UUID. Never log environment values. This is same-UID local binding, not a sandbox against malicious
code already running as Dan.

Every call issues a new native control, without a control deadline. The independent stdio process
awaits IPC while the host event loop keeps draining CLI stdout/stderr and approving permissions.
No callback is awaited from `NativeSession.project/stdout`. Reports carry request/response cursors,
generation, revision, request/response-arrival time, age and CLI version. Native measurement time
is explicitly null (the CLI supplies none); host arrival is not mislabeled as a provider timestamp.
A semantic message/model change
while awaiting reply, replaced generation/owner, aged reply (>30s), unavailable channel, missing
native fields, unverified API boundary/model/window or auto-compaction not confirmed off returns `ok:false`,
`fresh:false`, **null occupancy/window/target** and UNKNOWN advice; never reuse a prior measurement
as fresh. The 30s validity rule is observation-only, not an execution timer or cancellation.

Targets use **`oc_common.context_profile/profile_target`**, reading the one JSON authority in
`plugins/context-status.ts` from disk on every report. Native explicit model names feed that loader
unchanged. Managers use `handoff` (normally 60%, GPT 65%); Conductors use `conductor` (normally 70%,
defaulting to max(0.70, `handoff`)); workers/helpers/bases use `land_by` (normally 65%, GPT 70%).
Grok keeps 90% for every role on its 500K window. An explicit host launch `context_target` wins and
is preserved on same-UUID resume and Conductor self-resume. No copied target table. `LAND`/`HANDOFF`
means finish the current thing then output/PARTIAL or baton, not kill/compact. Unknown/stale means
no unattended continuation based on that reading. Seats use this same reading (D2) and are started
through `scripts/oc_claude.py`. Existing
pre-U07 sessions retain their original prompt/MCP snapshots; do not retrofit or restart them.

The role-selection code loads with the host: activate changes to it with `oc.sh claude_restart --warm`
without replacing native sessions. Once loaded, table-only target changes apply on the next report,
without a host restart. OpenCode installs and hot-loads its plugin with `restart_oc_server.sh --activate`.

### One incident feed and journaled recovery

`incidents(execution_id?:ID,cursor?:CURSOR,limit?:100)` returns `incidents`, durable next `cursor`,
`has_more`, `gap:false`; page until complete. Same cursor vocabulary as replay/raw. Each record:

```json
{"incident_id":"stable-key","execution_id":"cc-UUID","native_uuid":"UUID","generation":1,
 "time":0,"category":"unknown","handler":"escalate","source_cursor":"store:seq",
 "message_uuids":["input-UUID"],"detail":{},"task_acceptance":"unjudged",
 "escalation":{"status":"pending","target":"Dan|owning_conductor","owning_conductor":"explicit-handle-or-null",
 "parent":"parent-execution-or-null","owning_conductor_binding":"explicit|unbound; adapter must resolve program owner",
 "program":"program-handle","socket":"socket-handle","delivery":"local_incident_feed; adapter_delivery_pending"}}
```

`incident(execution_id,incident_id)` reads current projection/disposition. Unknown Manager errors route
to Dan; seats carry explicit `owning_conductor` launch metadata, parent, program/socket and
pending adapter delivery. Auth/financial problems always alert Dan. This is a **durable local alert**,
not a delivered Workflowy/browser notification; U05/U09 consume it. Operator
`resolve_incident(execution_id,incident_id,disposition:TEXT)` acknowledges, never accepts the task,
and appends a disposition event. Pending escalations never block a Send: a seat's are addressed to its owning Conductor and a Manager's to Dan, and the sender is the addressee, so the Send proceeds and the receipt records `escalations_open_at_send` (health `escalations_at_send: recorded`). An automatic recovery waits only on escalations about it (its own inputs, auth, billing, a failed recovery, a model mismatch), never on an unrelated one. A still-scheduled recovery yields to an explicit Send (`superseded_recovery` on the receipt, `recovery_superseded` incident); a claimed one still refuses. Every permission request
(full lexical request/reasons), denial, tool error, native retry, terminal error, crash, silence,
proved-exit marker clearing (`native_markers_cleared`),
recovery and infrastructure failure joins this feed. If the store itself fails, live
`incident_unpersisted` says so honestly; new input is withheld until `clear_infrastructure_error`.
The one-second supervisor scopes every failure to the session that raised it: a bad record, a
missing directory or a bug in one session's part of a tick is that session's `supervision_attention`
(its state/list record, health `supervision_attention`, one `supervision_failure` incident; the type
only, never the text), cleared by its next clean pass, and never marks any session `failed_storage`.
Only a failure no session explains (the recovery journal unreadable) sets health `supervision_error`
(with `supervision_error_detail`), which the next clean tick clears (`last_supervision_error` keeps it);
the guarded restart reports it, never refuses on it. A collection that fails on storage marks only its
own session; any other collection failure is its supervision attention.

Registry (`supervision.classify_result`), applied only to terminal result error envelopes.
Native result fields choose the handler. The latest primary assistant's typed error and
parameters are used only for the same generation and turn ending with `terminal_reason:api_error`;
child frames, earlier turns, an intervening ordinary assistant or a different explicit result
API cause cannot supply that evidence.
Only a rejected rate observation from this turn can supply a missing API cause, never an
allowed/warning observation or a rejection overriding another typed failure.

| Match | Handler |
|---|---|
| authorized interruption + interrupted/aborted/`aborted_*` native reason (2.1.300 ends an interrupted retry with `aborted_streaming`) | record; no continue |
| native sign-in time limit, or terminal auth plus matching native grant clearance | retain typed expiry; only an exact bound failure can hand off |
| `api_error_status:401`, `api_error_type:authentication_error`, or primary assistant `error:authentication_failed/oauth_org_not_allowed` | alert Dan; no auth changes/respawn |
| typed billing error, status 402/403, or `api_error:model_requires_usage_credits/long_context_credits_required` | alert Dan; no purchase/overage/fallback |
| `terminal_reason:blocking_limit/prompt_too_long/rapid_refill_breaker`, typed context API kind or context-window stop/cut | continuation needed; escalate, never auto-compact |
| `subtype:error_max_turns` / `terminal_reason:max_turns`; `subtype:error_max_budget_usd` / `terminal_reason:budget_exhausted` | continuation / configuration needed |
| known configuration `startup_failure_reason`, including `config_file_invalid` | configuration needed |
| status 429/529, typed rate-limit/overload error, `api_error:usage_limit_reached`, or this turn's rejected rate observation with no other typed API cause | wait, one new UUID `continue`; a usage-limit lockout (below) halts instead |
| typed native API/transport error, or an unrecognised terminal failure | durable escalation |

`subtype:success` may have `is_error:true`; a nonempty `errors[]` also denotes an error.
General `result` / `errors[]` wording never chooses a handler. Two existing wording rows
remain because CLI 2.1.332 has no complete stream discriminant: the exact native sign-in
time-limit sentence (ordinary authentication failure does not distinguish expiry), and
the legacy invalid-config/unknown-option match (unknown options can exit on stderr without
a typed result). The configuration fallback runs only when native fields did not decide.
These are unresolved schema gaps, not new regexes, retries or refusals.
Denials/tool errors
remain beside results, never algorithmic task failure (negative tests may expect them).
`origin.kind:task-notification` synthetic results are separate; first main result is not background
settlement. Every result has `task_acceptance:unjudged`.

Native Agent child frames (`parent_tool_use_id` non-null or `isSidechain:true`) remain in the
lossless raw feed, but never update the primary's context/model witness, Send receipts, retry
state or parent tool snapshots. Child permission requests still receive the same logged broker
decision. `task_started/task_progress/task_notification` retain background task observations;
a backgrounded task also keeps its tool's name, command (up to 1024 characters) and description
(up to 256), joined by tool-use id, plus the host-observed start time. Same-run level snapshots
preserve these fields; task membership and settlement rules are unchanged.
Background tasks do not block ordinary Manager Send after its primary turn completes, but native-only
completion/peer turns in running/requires_action state do. Tasks do
block intentional `close_input` and guarded restart while the owner is live or unproved:
closing the native conversation could lose them. After proved exit and settled drains, or host
reconstruction with the PID/start witness absent and UUID lock free, stale retry/background
markers clear automatically. Their exact old values remain in `native_markers_cleared` incidents;
`background_exit_unknown` stays a non-blocking observation for a Manager or an intentional close.
Resumes never inherit those markers.
A result that an authorized interrupt ended clears `native_retry_active` whatever its origin (a
background or task-notification wake-up turn included), so it no longer holds Send, `close_input` or
the setters until process exit.

### Proved loss: one classifier

`Supervisor.proved_loss` serves all three ways a loss is proved: `Supervisor.exited` (a live or adopted
session), `Host.reconstruct` (found dead) and `Host.recheck_orphan` (a process that outlived the host's
start, then ended). The evidence is taken before markers clear. Its branches, in order: a durability
gap with pending input escalates; a usage-limit halt with pending input escalates; an explicit
interrupt with pending input escalates; pending input is `crash_missing_result` with one same-UUID
recovery, or `startup_failure` if the process never initialized.

**Lost background work:** with no pending input, a non-Manager that has no intentional `close_reason`
and shows an unfinished background task, a queued wake or an open wake turn gets one recovery with no
source inputs (`background_lost`). This is every Conductor on a doorbell: its turn had closed, so
nothing was pending. The incident key is stable per lost generation, so repeated reconstruction cannot
make a second one. There is no waiter registry and no watched worker is restarted.

A proved-loss recovery's text adds to the usual `continue`: a background job or doorbell was lost, so
reconcile current worker Results and PARTIALs before repeating work and re-arm only the waits still
wanted; and a "user declined" caused by the lost transport is not Dan's instruction. On a sound
adoption none of this runs: tasks and their native wake stay alive and suffix frames observe them.

A late orphan's `ownership_unknown` escalation is answered when the recheck proves it gone, since left
open it would hold the recovery. Exit details are recorded, null when unknown; no decision reads an
unknown exit as success or failure.

### A Manager never gets a generic automatic continuation

Dan's rule: after a crash, a lockout, an interrupt or a host restart, a **Manager** gets no automatic
`continue`. Only Dan knows what changed meanwhile (another Manager, a sub-session, a ruling), so an automatic
continuation acts on stale context. `Supervisor.schedule` withholds it (`recovery_withheld`, escalated to Dan)
and `Supervisor.consider_recovery` cancels one scheduled earlier. Dan's next Send reconnects the Manager.
Conductors, seats and workers keep the one journaled automatic continuation. Adoption is not continuation:
an adopted Manager simply keeps running, and the host sends it protocol replies and readbacks only.

Labelled notifications are exceptions, not continuations: the lifecycle's observer-switch/explicit-notify outcome and specific post-stop failure/recovery
notice use the appropriate current-primary/current-Manager reconnect/exact-receipt
path (below). They carry no original input and ask the Manager to inspect current work and coordinate
Conductors at existing program authority. Generic crash, interrupt, restart and
weekly-window Manager continuations stay banned. A proved sign-in expiry uses the exact handoff
below, not a generic continuation or a new default.

### Stored login expiry: exact generation handoff

Each new stored OAuth generation can retain its native account identity, folder, auth mode
and refresh-grant witness. Access-token refresh does not renew that grant. The native sign-in
time-limit error is distinct from ordinary auth and quota. A matching `loginEnded: time_limit`
or explicitly cleared OAuth token pair can also establish expiry with terminal auth or a newly
proved unexpected exit during unfinished work. A missing file, a clock alone, or a file from a
different login does not establish a failed generation. Older adopted owners without a witness
remain alert-only; adoption does not guess or retrofit a credential.

An exact expiry marks only that grant unusable for new work. Only the failed generation can be
closed, through the normal idle `close_input` path. If it still has work or ownership is
uncertain, the host leaves it alone. Once the old owner and drains are gone, the existing
recovery journal claims one same-UUID resume. Admission pins a different enrolled Max login,
preferring current weekly headroom when available; unknown quota or expiry does not exclude
an otherwise verified login. The selector is unchanged. The affected conversation, including
a Manager where applicable, normally gets one labelled reconciliation input under an exact receipt, not
the failed input. The sole original-input exception is the annual zero-effect proof below.
A cancelled or superseded handoff is never rearmed. No peer or a failed
handoff is retained for inspection, not retried. The Manager on duty or inbox gets one labelled
outcome per failed grant without reopening an unrelated Claude recipient. Read individual
recovery receipts for other affected UUIDs.

For annual OAuth, the native primary `authentication_failed` assistant error must agree with
the same turn's terminal auth result on the exact annual generation and revision. Monthly
sign-out, the annual end estimate, a generic 401, a lost transport, or a quota rejection do
not establish that fact. The existing recovery receipt prefers usable monthly OAuth for that
same account, then a usable authorized stored OAuth peer. It admits that route once after
settlement and proved exit. The duty notice distinguishes a same-account fallback, recovery on
another account, and an unsuccessful handoff. Enrollment replacement never relabels the old
process or changes which revision its failure belongs to.

An annual failure retires that revision for future launches, forks and resumes. The same
account's monthly sign-in is verified instead, with one fallback warning; selection is unchanged.
`claude_accounts status` and the App show **annual token revoked**, the monthly route and
`oc.sh claude_accounts setup-token LABEL` to re-mint it. Only a newly stored annual revision
re-enables annual launches; monthly renewal does not clear the failed revision.

When the exact failed input has an acknowledged receipt, its only assistant output is a
zero-token `<synthetic>` auth diagnostic, the terminal usage is explicitly zero, and no
native assistant, stream, tool or background activity occurred, recovery re-delivers its exact
submitted text once under the recovery's retained action UUID. Its original text and sender
stamp are preserved. Any model or tool activity, unknown usage or uncertain effects keeps the
existing no-replay reconciliation. A synthetic diagnostic is not an execution-model witness
and cannot raise a separate model-mismatch alarm. The App labels it as sign-in recovery
rather than presenting a raw error as the answer. A failed handoff records its stage and
controlled reason in the recovery and the host's `service.log`.

### Watch coverage: the engine's, not the host's

The host keeps no watch coverage. The watch is a standing role of the engine (spec [ap:D0GOY0] §11.3, §13, §16): its
check-in is a duty the engine's keeper (`oc-engine.service`, outside the host) wakes on whoever holds the role, its
health is Seats' one reading, and its coverage notices to the primary are Seats' (`oc.sh standing ack REV`). The host's
old `watch_coordination.py`, its verbs `watch_update` and `watch_status`, `Supervisor`'s watch tick and proved-loss hook,
the agenda's `watch` kind and the start's walk of watched conversations are deleted; the `watch_coverage` and
`watch_notices` tables of an older store are left unread. CLI details: [REFERENCE](REFERENCE.md#watch-coverage-and-the-primarys-check-in).

### Usage-limit lockout: halted, never resumed automatically

Dan's rule (2026-10-22): when the account is out of its usage window, no session sleeps until the reset
and no session is scheduled to wake or continue there. The signature (`supervision.usage_lockout`) is
Claude Code's own `rate_limit_event` `rate_limit_info`: `status:"rejected"`, a usage-window
`rateLimitType` (`seven_day`, `seven_day_opus`, `seven_day_sonnet`, `seven_day_overage_included`,
`overage`, or a newer `seven_day…` window), no overage in use (`isUsingOverage` not true) or available
(`overageStatus` not `allowed`/`allowed_warning`), and a `resetsAt` still ahead. It counts during a 429
`api_retry` (either frame order) or on a terminal capacity error. An ordinary capacity 429 or 529
carries no rejected window and keeps the unbounded native retry of the launch profile. Then:

1. The host records `quota_halt` on the session (`status`, `rate_limit_type`, `resets_at`, `authority`,
   `attempts`) and raises one `quota_halt` incident (`alert_no_retry`, escalation target Dan; its
   detail names the reset and the way back). A still-scheduled recovery of the session is cancelled.
2. Mid-retry it ends the turn through its own correlated `interrupt` control (no signal), authority
   `usage-limit lockout: <type>, resets <time> …`, `cancel_queued:true` (queued inputs are cancelled;
   their texts stay in their receipts). A failed interrupt (`quota_halt_interrupt_failed`) is tried
   again on a later retry frame, at most 3 times; any operator interrupt also ends it.
3. The interrupted result marks it `halted`. No recovery, crash recovery or `continue` is ever
   scheduled for a halted generation (`recovery_withheld` / `quota_halt_missing_result` incidents).
4. Every few seconds the supervisor closes a halted process's input once it is provably idle (the
   operator-close holds, plus no wake-up due; an unknown task level is read back first exactly as
   the guarded restart does): `close_reason:"quota_halt"`, status `closing` → `closed`. A background
    task keeps it open until the task ends or an explicit account switch retires its proven observation mechanism (below); a wake-up turn that hits the limit again is halted the same way,
   and so is a Send that reaches it while still open: a rejected window still ahead survives the Send (the
   process keeps the login it started with, and Claude Code repeats an unchanged rejection at most every
   30 s, so that turn may bring only the 429 retry).
5. The way back is any ordinary operator action: the Manager's pane Send reconnects as a new
   generation, a seat's `oc_seat resume` / `oc.sh claude follow-up` resumes it (closing a still-open
   halted process first), both on whatever login is current. A new generation carries no
   `quota_halt`; the next accepted input moves it to `last_quota_halt` and dispositions the
   `quota_halt` escalation. Nothing here refuses Send, interrupt, close, resume or the guarded restart.

`oc_seat wait`/`oc.sh claude wait` report a halted session as needs attention (exit 4) with one
`⛔ HALTED: Max usage limit reached (…, resets HH:MM)` line and the valid follow-up command;
`info` and `oc.sh sessions` show the same.

`recoveries(execution_id?:ID)` returns durable `recovery_id,incident_cursor,source_message_uuids,
reason,due_at,delay_basis,action_uuid,submitted,status,original_replay:false,effects`.
Status scheduled → claimed **before launch/write** → accepted → completed/blocked. A resume refused
before launch by the account/host transition gate returns to scheduled; later supervisor ticks retry
the same action once the gate opens, with no waiting cutoff and without spending its recovery. Other
failures still block. Explicit
numeric/ISO reset/retry metadata governs waiting when available; otherwise conservative fallback
**one hour** (human reset prose is not guessed). `system/api_retry` never causes a host Send and
blocks a scheduled continuation while the native process is live; proved exit clears the stale
retry flag. Recovery text starts `continue`, instructs inspection of native
interrupted-tool/history receipts/postconditions, and contains no original input. Uncertain source
receipts keep `effects:uncertain` and `superseded_by_recovery`, not completed. One automatic action per
lineage; repeated failure or restart finding an uncertain claimed action escalates, never storms.
`resolve_recovery(execution_id,recovery_id,disposition:TEXT)` explicitly cancels a still-scheduled
action or dispositions a blocked/completed one after inspection. Claimed/accepted actions refuse, and
so does work a live owner may still be doing (an input its own turn may still answer, unsettled
background tasks, a native retry); a proved-gone owner, or inputs an earlier generation accepted,
never do. It does not release the inputs (`release_input` does, and dispositions the recovery with
them); acknowledgement never blindly cancels/replays an uncertain send.

### Manager notices: defer and cancel one delivery

`QuotaWake.control_episode(episode, action, authority)` synchronously defers or cancels **that exact episode**
(`action: defer|cancel`, nonempty operator authority). It commits `deferred_by_operator` or
`cancelled_by_operator`, `due_at:null`, the retained `original_due_at`, operator authority/time and a
`quota_episode_control` event cursor before stopping any pending notice admission. Its structured reply
includes the exact retained `record`, a `display` projection and the existing exact `receipt` if one was
already admitted. Repeating the same action/authority is idempotent. Neither action erases affected work,
changes the message UUID, resumes work, or changes another episode's delivery.

An in-flight reconnect finishes normally and rechecks the durable control before Send. If notice Send is
still waiting for its command lock and has no receipt, only that private pre-admission task is stopped;
unrelated inputs and watched work are untouched. An already admitted Send may complete: operator status
and the null deadline remain, while `delivery_status` separately retains `sending`, `sent` or
`delivery_problem` and `display.send_admitted`/`receipt_status` show the actual receipt. A cancellation
request is not a claim that admitted input was unsent; late acknowledgements remain visible without replay.

### Default for new work: immediate account selection

`bash scripts/oc.sh claude_accounts use LABEL --json` calls host `use_account`: no host restart,
fleet wait, Manager end-turn, TaskStop, observer retirement or wake notice. Status keeps `active`
as an alias and exposes `default_for_new_work`, `running_accounts` and
`running_accounts_available`. Desktop and phone Context say **Use LABEL for new work**,
**default for new work** and **still running on …**; each session retains its actual login.

Fresh workers/seats/new Managers, ordinary seat forks and ended non-fork resumes capture the new-work
default account/revision for quota guard and launch. A proven self-fork (a Manager's, or a Conductor's
`fork --self`) follows the login its base's live generation runs on now, for the same model with fresh weekly room; its ended resumes follow the fork's own login under
the same rule. These exceptions never change the selector or propagate to fresh child launches.
An admitted launch retains that capture across a
concurrent selector change. LIVE follow-ups, idle Send and native internal subagents keep their
process's account. Global cap unchanged; quota guards/reports are account-specific.
Notices stay at most 4,096 UTF-8 bytes, without per-session lists. Selecting adds no confirmation
or quota-check gate; a default change is not a restart receipt or session migration.

For an enrolled annual route, admission captures the selected label and one private annual
revision. Native preflight and spawn use that same value; the capture never enters settings,
argv or the session record. First-party annual route evidence does not assert an optional
native email or Max plan that was not reported, and a contradiction is not accepted. A
working annual route does not depend on monthly sign-in or meter health. If the annual
credential cannot be captured, admission explicitly chooses same-account monthly OAuth,
which must pass native verification before spawn. A committed auth failure makes its exact
annual revision unavailable in that same capture path; a missing file or estimated date alone
does not establish revocation. This fallback never selects a different label.

Stored OAuth preflight still uses the captured folder's `claude auth status --json` and any exact
expiry fact for that stored grant. Its JSON expiry is the late edge of Claude Code's
three-day sign-in window. A native sign-out or arrival at the early edge refuses
**only a new process generation**. Unknown expiry warns and does not refuse.
The live allocator excludes known unusable logins from proposals. Existing live
Send and follow-up paths do not consult this deadline. Renewal and warning steps:
[ap:MKM0TW](https://workflowy.com/#/a1b2c3d4e5f6).

Health `fork_login: 1` gates the additive fork account parameters. `admit_account` takes
`execution_id` plus, for a self-fork only (a Manager's or a Conductor's), `fork_from`, `fork_self_binding`, `model` and
`login: "parent"|"default"|LABEL`; a fork resume uses `resume: true`. It proves the base's binding
through `fork_base`, captures the chosen account and returns its exact UUID-bound admission ticket
plus `fork_login: {requested, source, reason, label}`. `launch` consumes that ticket; without one it
uses the same admission owner before waiting on the launch lock. Records retain the decision.
`resume_snapshot` goes through that same path, retaining the exact stored launch snapshot.
`credential_binding` in the admission reply carries only `mode`, `label`, and `revision`. An
explicit monthly fallback has `revision: null` and a separate `admission_warning`; this is a
route choice, not a successful launch. A generation's own binding may also carry its native
folder and observed identity. That optional native identity is not the routing account identity.
For annual meter evidence, join `generation` to `last_rate_limit_generation` and `account` to
`last_rate_limit_account` on the same row, match the bound label and revision, and use the original
`last_rate_limit_at` and `last_rate_limit_cursor`. A resumed generation does not inherit an old frame.

Parent affinity reads only the latest identity-matched `quota_readings` weekly meter from the usage
database, read-only: below 90%, at most 2 hours old and the reset still ahead. Missing/stale/unknown
room or a different model chooses the captured default. Explicit labels use the enrolled account
resolver and the existing quota guard, not the parent heuristic. The margin is admission only,
not a runtime spending limit. `oc_claude.account_admission` sends these fields only to a capable host;
an older host keeps legacy default behavior with one line. The CLI flag is
`oc.sh seat quick --fork-self --login parent|default|LABEL`; OpenCode forks refuse it.

Ordinary `prepare_shared_directory` skips all `.claude.json` preference rewrites; enrollment/full
stopped maintenance may mirror. Selection needs no restart; existing processes continue honestly labelled.

### Warm host restart: keep work running

Use:

```bash
bash scripts/oc.sh claude_restart --warm
```

This queues **the existing restart lifecycle**, not another service. It prints **QUEUED, not
restarted**, an operation ID, and the exact status/recover commands. There is no quiet check,
settlement wait or Manager end-turn requirement: a running Manager and background jobs keep
going. The coordinator journals warm mode before effects, verifies the exact old host's
PID/start witness, sends that host one SIGTERM, observes that witness gone, then observes or
starts the replacement on the same root and socket. A dark socket alone is not exit proof.
Ordinary health and one list page prove the new service; native-absence checks are deliberately
skipped. No native process is closed, signalled, interrupted or sent user input by warm mode.

Channel sessions keep their process, UUID, generation, current turn, account, actual credential
binding and launch snapshot. A stored OAuth owner is not relabelled as annual; the annual
capture applies when it next launches a process. Tools and
model calls can keep running during the gap; their next host-dependent call may wait. Adoption
is not a new turn: a Manager receives no automatic continue, resume or restart notice. Pipe
sessions (pre-installation, or a failed/pending binary probe) are **pipe, interrupted**, not
adopted: host exit closes their pipes, an idle CLI ends, and a busy one can finish its current tool
before a later tool meets the transport's false refusal and stops. Eligible work uses crash recovery
only after proved exit, with no automatic Manager continuation. A long background doorbell can keep
its old pipe CLI alive, so a fallback Conductor may not return immediately: recovery waits for that
CLI's end or proved exit.
An uncertain session is left untouched for inspection or a later compatible host to adopt.

The result and pop-up say **N adopted · E ended · P pipe, interrupted · U uncertain**, taken
from the replacement's `health.warm` ID lists. Each category names its sessions and path;
partial continuity is a prominent warning. Exit 0 proves a replacement, not finished tasks.
Status retains these facts even after the coordinator exits:

```bash
bash scripts/claude_restart.sh --status OPERATION_ID
bash scripts/claude_restart.sh --recover OPERATION_ID
```

Recover reads the stored mode; do not resupply `--warm` or process-moving options. It observes
an already-started successor before attempting any start and never stops another PID. A slow,
viable starter stays **starting** without a startup death deadline or kill. If startup fails,
the command exits nonzero and the log/pop-up says **host not ready; sessions wait at their next
tool call**, with `<state-root>/service.log` and the same-ID recover command. Fix startup or
restore a host with the channel reader, then recover that operation; do not queue a new restart.
A recover or second warm refused during an unfinished operation reports that recorded operation's
effects, service state and status/recover commands. Its own empty effects do not mean the old host
was never signalled or replaced.

A queued warm restart can be refused for minutes as **Claude account/host transition in
progress** (`transition_lock`: a launch or an account step holds the host's transition lock). That
refusal comes before any stop and is safe to retry, so the queued job retries every 15 s
(`--interval`) for up to an hour (`--timeout`) and goes through by itself once the lock settles:
once, right after a `claude install`, it took about ten minutes. Poll `--status`; never queue
another.

Host-code changes normally use `--warm`. A Claude Code binary update alone needs no host
restart: future processes use it and the automatic binary probe chooses channels or pipes.
Prompts, settings, role and MCP changes reach a generation only through a new process, not
through adoption of its existing process.

### Move everything now (restart): Manager-requested maintenance outcome

The default remains **guarded**. Use it to move every process to one account or launch
snapshot, or before rolling back to a host without the channel reader. Unlike warm mode it ends
native processes after settlement. For example:

```bash
bash scripts/oc.sh claude_restart --account LABEL --close-idle
```

An account switch always notifies the current Manager. `--resume UUID` and `--launch-manager …`
are for a plain restart: with `--account`, `--resume` is noted and not used and `--launch-manager`
is refused; `--notify-manager` is retired (accepted with a note). `--account`, `--close-idle`,
`--compact-store`, `--resume`, `--launch-manager` and `--notify-manager` belong to guarded mode. Combining any of
them with `--warm` is an argument error before queue detachment or host effects. `--compact-store` converts
`host.sqlite3` (directly on `owner.store.db` outside any transaction, bumping `meta.working_store_compaction_generation`
before `VACUUM`) and offline `rows.sqlite3` to `auto_vacuum=INCREMENTAL` + `VACUUM` once on the forward guarded path
after proved native and old-host absence, never during `--warm` or recovery. Ordinary
**Use LABEL for new work** remains immediate and restarts nothing.

#### Observation-only full restart maintenance

An explicit `--account LABEL --close-idle` switch on the current host automatically inventories what holds the
old login. Pure `sleep N` / `sleep N; date -u`, `oc.sh timer`, the current `oc_seat.sh`/Python and
`oc.sh seat|claude wait` session/socket doorbells, and finite recognised read-only polling bodies are typed
observations. The **whole executed input** is inspected from scoped raw tool records, including child Bash;
the cropped 1024-character command and task description are never evidence. A timeout does not make a
test/export/edit/Agent disposable. Mixed effects, an unknown command/run, an open turn, accepted input,
native retry, permission/queue ambiguity or broken ownership identify the exact blocking session/task/reason.

For an owner containing only proven observers, the switch commits every obligation and its master/per-program
report identities before stopping anything. It freezes **that exact native PID/start witness**, drains and
revalidates output and descendant ownership, then shuts down that one observer-only native owner. It never
signals a process group, another owner or the watched worker. This is deliberately not “ignore background
tasks and EOF”: real no-inference native probes showed that EOF, a late `stop_task`, a notification UUID and
an interrupt sweep do **not** reliably prevent naturally completed tasks from opening another old-login turn.
Exact frozen-owner shutdown does. A model request already dispatched before the freeze cannot be recalled;
its real receipts remain a pre-boundary race. Genuine work discovered during revalidation is left alone.

The normal guarded host/PID/exit/drain/account-selection/replacement-health checks still run. Every full-record
restart read exhausts `list_all`, including settlement re-reads, owner-proved-gone polls and the final guard
before the signal. Replacement observation, host-local readiness and read-only status only need to prove
that `list` answers, so each asks for one summary page (`paged:true, limit:1`); an old host still answers
its original single array. The pane's Everything live also exhausts the shared reader, giving each host
page its own existing 12-second observer budget before list-shape validation and name attachment. Switch retry,
timeout, cancellation or failure keeps actual stop outcomes rather than pretending waits remain armed.
Native `stopped` is not watched-job completion; a shell that exited while frozen may have an unobserved
completion/failure and is explicitly marked for reconciliation. A host crash retains exact retirement intent;
restart may finish a still-frozen exact observer-only shutdown after revalidation, never signal a reused PID.
A crash in the sub-second window before the intentional-close reason commits can bring a Conductor back
for one small recovery turn; it creates no second writer and never automatically continues a Manager.

`observer_recoveries` retains one master index and one report per affected **program**, including the
Conductor's own waits, direct workers and helpers with immediate parents. The index is captured into the newest
Manager-Session-NNN Dock (`index_parent`, the rule `verify_manager_session` uses), never the Manager Sessions root,
which holds permanent pages only; with no session Dock it stays local and pending. Manager, standalone and unresolved
ownership have separate index sections. Reports resolve current extant Conductors on either backend at
publication/recovery time; a historical Conductor SID is provenance, not the destination. Independent
background publication never holds the switch; it runs in the host on the stdlib `WorkflowyHTTP` client,
because the host's python3 has no FastMCP or MCP SDK. A verified switch stages one exact-UUID index notice to the
current registered Manager through the existing receipt/reconnect path; it does not wake/resume every leaf.
The index and notice can remain locally pending while Workflowy or a Manager is unavailable. Pre-stop
refusal/cancellation retains partial effects but does not trigger exhausted-account recovery inference.
A post-stop failure is deliberately eligible once verified service returns: old-selector restoration
is a failed switch with old service ready, not completion; committed-target recovery continues there.
The shared finalizer handles normal/recover/restore/bound-host evidence without waiting for publication.

**Each affected program's current Conductor is told directly** (`conductor_notice.py`), so no retired wait
depends on a Manager remembering it. Only a switch that reached its destination with verified service (never a
restored old login, a warm or a plain restart) stages, in the finalizer's admission, one entry per program report
in the operation's own row (`conductor_notices`). The host's supervision tick resolves that program's current
Conductor at delivery (registry and live sessions, either backend; never a Manager), records recipient, message
id and text before any send, and sends one labelled `🔁 ACCOUNT SWITCH NOTICE … not Dan.` naming the retired waits
and asking it to re-arm only what it still needs. A retry reconciles that exact id (the host receipt, OpenCode's
prompt evidence) and never sends twice. An ended Claude Conductor is resumed first through `resume_snapshot`
(same UUID, its live-owner/witness/owner-lock guards, on the new-work login); a generation still running on the
login the switch left is never sent to; a busy Conductor takes it as a steer at its next tool step. An undeliverable
notice retries every 30 s and is recorded `expired` after 6 h, never sent late; `--status` shows each delivery.
The Manager's index notice says so and leaves the Manager its own, standalone and unresolved waits, and any
program notice not sent; the Manager still inspects actual results/errors/sockets where it coordinates.

Page AP-IDs and create intent are durable before publication. Lost create replies reconcile the same AP-ID;
the Workflowy capture API supplies no caller idempotency token, so an ambiguous missing cached read is **not**
permission to create a duplicate. Such a create stays explicitly uncertain with its local report available.
This is not a promise of automatic exactly-once page creation after a request whose admission cannot be
determined. No account/credential or OpenCode in-flight Authorization migration is inferred from these records.

New restart/switch recipes and action evidence extend `observer_recoveries.transition`; there
is no sidecar selector or parallel notice authority. `facts` is its sanitized derived summary.
One `observer-switch:<operation ID>` episode is retained before stop, not yet due. Observer-switch
success or explicit notify authorizes completion delivery; a failed post-stop lifecycle authorizes
its narrow labelled recovery outcome once service is usable. Plain successful restart/resume
sends no turn by default. Previously admitted legacy `account-switch` episodes keep their exact
UUID/recipient receipts, never migrate into a second semantic notice.

`QuotaWake.advance` owns current-Manager reconnect and initialized/writable/settings observation.
No registered Manager means pending, not a newly invented conversation. The exact recipient,
generation, text and message UUID become immutable before possible Send admission; every existing
receipt, uncertain included, reconciles first and prevents semantic replay/retarget. Labels are
`AUTOMATED ACCOUNT SWITCH COMPLETE`, `AUTOMATED ACCOUNT SWITCH FAILED — SERVICE RESTORED`, or
`AUTOMATED RESTART RECOVERY`, all followed by “not a new message from Dan.” They retain actual
account/epoch, short first/latest failures, exit/service proofs, Manager state, counts of partial
obligations/receipts and local status/recover/publication facts. New lifecycle, observer-index
and legacy switch notices have a hard **4,096-byte UTF-8 ceiling**; no per-session maps or operation dumps
are inlined. Full receipts stay in the existing local records; the lifecycle notice gives the master
index and exact `--status` / same-ID `--recover` commands. Fresh quota is optional, not a recovery dependency. Scheduled is
not delivered, and ACK/started/completed is transport delivery, never accepted task completion.
Exact defer/cancel survives finalization and late admitted receipts; the host never decides to switch
accounts or resume all watched work.

Launch/control models are `haiku`, `sonnet`, `opus`, `fable` or explicit
`claude-{haiku,sonnet,opus,fable}-VERSION` names (Claude Code 2.1.299 offers Fable 5.1 on Max as
`fable` → `claude-fable-5-1`, effort low…max). Fable 5.2 runs by its full id `claude-fable-5-2` only (on
2.1.300 the `fable` alias still means 5.1); every effort applies and reads back, but the CLI does not know
the model, so it prints `[claude-code:unrecognized_model]` on stderr (kept raw, harmless) and assumes a 200K
window that refuses a longer turn: every launch carries `UNRECOGNIZED_MODEL_ENV`
(`CLAUDE_CODE_MAX_CONTEXT_TOKENS=1000000`, `DISABLE_COMPACT=1`), which gives it its real 1M until Claude Code
knows it. Provider aliases and special paid-context/entitlement routes such as `[1m]` refuse until
separately qualified; this is no automatic billing/fallback promise. Context uses the live native window.

Crash = accepted unfinished input + proved PID exit, **even exit0**. Drain buffered results before
judging; keep ownership until the output drains, reacquire and resume **same UUID** with stored snapshots and
current verified choices. EOF while possibly live, unknown owner, unindexed raw gaps, deterministic
startup failure or unresolved setting/interrupt effects never authorize replacement. Intentional
idle exit is not task failure.

Default silence observation threshold **600 seconds**, configurable via host `--silence-threshold`
before `start`/`serve`. Active turn/initialize/control/native-retry/background silence records
onset/duration/recovery, timed by supervision's own clock (the last chunk read from the process, or input or control
written to it, since this host attached it). The record's `last_activity_at` dates only the session's own activity:
its launch, an input, or a frame of its own, never a `control_response`, a readback's task snapshot or other host
traffic. Every start re-derives it from the journal for each record it walks (`supervision.activity_event`,
`syncer.rederive`). **Zero kill, signal, interrupt, close-stdin, abort, resend or relaunch effects**.
One-second observer cadence and control polling cadence are not deadlines.

## Launch and permission policy

`scripts/claude_headless/launch.py::build_launch` returns fixed `argv`, sanitized private `env`,
secret-free `safe` record and maintained `profile`. It pins `/home/daniel347x/.local/bin/claude`;
stream-json both directions, verbose/replay/partial output, fixed `--thinking-display summarized`
immediately after `--include-partial-messages` for **fresh launches and same-UUID resumes**, stdio permission host, **host/manual**,
`--setting-sources ""`, explicit model/effort/UUID or same-UUID resume (or a fork, `fork_from`: `--resume BASE
--fork-session --session-id NEW` from the base's stored snapshot, the only launch carrying `--fork-session`), private settings/prompt files,
and strict explicit Workflowy + session-bound context MCP. No shell string, arbitrary extra flags, allow-list, bypass,
`dontAsk`, API fallback, turn/dollar/global wall-clock cap. Login is unchanged and must be native
`claude.ai` / `firstParty` / `max`; initialize must corroborate Claude Max before Send. Version is
read without upgrading. No credentials, email/account IDs or inherited env values enter launch logs.

Every Manager generation (fresh or resumed) also sets the request-shaping environment `MANAGER_REQUEST_ENV` (`CLAUDE_CODE_FORK_SUBAGENT=0`) and stores it in the record as `request_env`: Claude Code's own native fork subagent (Agent's `subagent_type: "fork"`, on by default in 2.1.302) stays off, and the Manager's quick work goes through its own seat fork (`oc_seat quick --fork-self`, below). The gate changes the Agent tool description every request carries, so a fork of a Manager and its resumes re-apply the base's recorded `request_env` byte-identically, and the fork's first call still reads the base from the prompt cache.

Fresh role persona/tool choices come from `config/claude-headless-roles.json`: Manager replaces the
coding prompt, explicitly selects eleven built-ins (including Grep/Glob, background Bash/TaskStop, Agent
and SendMessage for its own native subagents), and disables skills; MCP tools remain strict/eager. Seat roles name their tools too, so settled seats
are collectable, and every seat role carries the same nine built-ins (Dan's all-or-nothing ruling)
`[Bash,Read,Edit,Write,Grep,Glob,WebFetch,WebSearch,TaskStop]`: `conductor` replaces the coding prompt,
`worker`/`helper`/`base` append to it; none has Agent or Monitor, and all disable skills. That is
availability, not authority: a Conductor still never writes code. `config/claude-headless-settings.json` carries
the description cap16384, eager tool setting and empty attribution/no-git-instructions policy.
The single inventory, rationale and rollback switches are in
[Repository-owned Claude Code customizations](claude-headless-manager.md#repository-owned-claude-code-customizations).
Resume retains the original role policy from `launch.json` (pre-policy runs use append/default),
as well as immutable prompt/settings/MCP except the audited Workflowy URL token migration.
Python host-code changes normally use `oc.sh claude_restart --warm`, keeping existing processes and snapshots;
use the guarded path above to replace those processes. Warm sends no turn. A guarded plain restart sends no turn;
an account switch always sends the current Manager the labelled outcome notice above.

Every Manager launch/resume also generates `agents.json` from `quick-worker/AGENTS.md` via
`claude_headless.quick_agent.manager_quick_definition`, supplying its file with native `--agents`.
The private snapshot/source hashes are recorded; no inline doctrine enters argv. This is
launch-local, never a `~/.claude` or project agent install. The child's `model:inherit`, omitted
`tools` and `disallowedTools:[Agent,SendMessage]` inherit native model/MCP tools while preventing native
grandchildren and keeping SendMessage the Manager's own. Inherited child-model override/force environment variables are sanitized. Primary
prompt/settings/role policy and non-URL MCP bytes still remain immutable on resume; refreshed child doctrine does
not retrofit Agent availability or the primary overlay into an old Manager. Restart composition
preflight checks the quick doctrine before host contact, and actual launch regenerates it again.

`launch.thinking_display_requested:"summarized"` records the requested display mode, not verified
settings readback. The hidden native CLI seam is pinned/probed on **2.1.299**; the public Agent SDK
equivalent is `thinking:{type:"adaptive",display:"summarized"}`. `showThinkingSummaries:true` alone
does **not** request summaries in headless mode on that version. Summaries are display-only,
not raw reasoning, assistant prose or Refine context. Old omitted blocks cannot be recovered from
their signatures. Resume leaves old prompt/settings/MCP snapshots byte-identical and requests
summaries only in the new process; no immutable old launch record is rewritten.

The maintained `config/claude-headless-settings.json` materializes the scratch hour profile with
compaction/memory/fast-mode off, byte watchdog/body-idle off and parsed-event/API/MCP timers at one
hour. **Positive `CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS` is absent and inherited values are removed.**
`CLAUDE_CODE_RETRY_WATCHDOG=1` stays on; MaxRetries15 is not a promise every failure retries forever.
Capacity retries stay unbounded; a usage-limit lockout's retry is ended by the host
([halt](#usage-limit-lockout-halted-never-resumed-automatically)).
Sanitization also removes all `ANTHROPIC_*`, `CLAUDE_CODE_USE_*`, injected OAuth/helper/simple/bare/
fast-mode/provider/model-remap/alternate-config-dir settings and inherited turn/budget caps.
It also removes the session context of whoever started the host: a Claude Code session's (`CLAUDECODE`,
`CLAUDE_CODE_SESSION_ID`, `CLAUDE_PID`, its messaging socket and token …) or an OpenCode shell's
(`OPENCODE_SESSION_ID`, `AGENT`, `OPENCODE`, `OPENCODE_TERMINAL`, a stale `OPENCODE_PTY_HANDOFF`), so a host started
from any agent's shell launches clean sessions; `removed_env_names` in the launch record names them.
Native model, artifact, transport and managed-policy limits still exist.

Workflowy URL: explicit operator override → `WORKFLOWY_MCP_URL` → dynamic WSL default gateway,
port8766 `/mcp`. Userinfo/query/fragment endpoints refuse (no credential-in-URL launch log).
`mcp.json` contains `timeout:3600000` and literal `Bearer ${WORKFLOWY_MCP_BEARER}`, not OpenCode's
`{file:...}`. The bearer is read from the existing broker file or supplied environment and lives
only in the child environment; it is not extracted from subscription auth or stored in argv/config.

On resume, re-resolve the current environment/gateway endpoint unless the stored launch records an
explicit operator URL. Only `mcpServers.workflowy.url`'s JSON string token may change; every other
snapshot byte remains exact. `workflowy_endpoint_reresolved` records prior/current URL and generation.
Process collection is native idle/empty-level proof, not silence: see the single
[lifecycle contract](claude-headless-manager.md#conversation-and-process-lifecycle-contract).
Health/state expose the default 3 h threshold and the pass cadence (each pass checks every live process,
health `collection_scope`); unknown evidence stays running.
No Claude Code version is pinned: each process must prove the collector's capabilities in its own
native output (health `collection_gate: native_capabilities` and `collection_native_proof`; state
`collection_refusal` names what a refused process lacks).

**ALLOW BY DEFAULT:** every native `can_use_tool` is journaled and answered (Workflowy first waits
for its initialize-only capability probe, described above):

```json
{"type":"control_response","response":{"subtype":"success","request_id":"<same-id>","response":{"behavior":"allow","updatedInput":"<original input JSON value, not this placeholder>"}}}
```

The existing **root-search refusal** remains: a Bash, Grep or Glob call that walks a whole tree from a
repository root or above, or searches across the repositories under a folder above them, is answered
`{"behavior":"deny","message":"…"}` instead, its permission record carrying `behavior: "deny"` and a
`root_search` record ([root-search guard](root-search-guard.md); any doubt allows). A permission
request carries no folder, so it is judged with the folder unknown (never the launch folder). Each
generation's record says whether its settings env makes Glob honour `.gitignore`
(`glob_honours_gitignore`: `CLAUDE_CODE_GLOB_NO_IGNORE=false`, forced on every fresh launch; a resume
keeps its stored settings), and Glob is judged by it.

**The root-search hook.** Every launch's `initialize` registers one SDK hook,
`{"PreToolUse":[{"matcher":"Bash|Grep|Glob","hookCallbackIds":["root-search-guard"],"timeout":3600}]}`
(`INITIALIZE_HOOKS`), so Claude Code sends every Bash, Grep and Glob call, including those it would
approve itself, as a `hook_callback` before any permission check, carrying the folder its shell
stands in (`cwd`). The host answers each one at once: a root search, or on Bash a delete the
[delete guard](delete-guard.md) refuses in enforce, gets
`{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"…"}}`,
which Claude Code shows the model as the tool's error; anything else gets `{}` (no opinion: the
normal permission path follows, and does not judge that call again). Each answer is journaled in the
permissions table (`kind: "hook_callback"`, `behavior: "deny"` or `"no_opinion"`, `hook_cwd`,
`cwd_known`) with a `hook_decision` event; duplicate request IDs replay. Callback hooks are not
settings: the effective-settings readback carries none, and the collector's readback `initialize`
(no `hooks` key) keeps them. Nothing hangs on the hook: a host that stopped answering for its
`timeout` (3600 s) would make each Bash, Grep and Glob call fail with Claude Code's "PreToolUse hook did not
respond before its timeout" error (the call does not run; the turn goes on).

**Its witness.** The hook rests on undocumented Claude Code behaviour, so each generation checks it
as it runs (`NativeSession.root_search_witness`; record `root_search_hook`, reset at each launch): a
main-thread Bash/Grep/Glob call whose result is not an error but which the hook never answered
(`missing_callback`), a hook call with no `cwd` while no other main-thread Bash runs (`cwd_missing`),
and a denied call that ran anyway (`deny_ignored`). Each is flagged once per generation as a
`root_search_hook` incident with an escalation naming the Claude Code version (no input named, so no
recovery waits on it; nothing is refused or delayed). `state` carries the counts; health
`root_search_hook` sums them by Claude Code version (`generations`, `seen_answering`,
`results_checked`, `flagged`), names flagged generations and shows the guard's `extra_roots`. After
a Claude Code update, one health read after any session's first Bash/Grep/Glob call says whether the
hook works on that version ([root-search guard](root-search-guard.md), "Is it still working?").

The real `updatedInput` is the input's **original lexical JSON slice**, with only the reserved
Workflowy invocation member spliced for capable daemons, avoiding float/Unicode/escape roundtrip
changes. No `updatedPermissions` is ever emitted. The full input/request and all
optional fields (workingDir, safetyCheck, consent, matched rules, suggestions, etc.) remain private
in the raw frame/permission receipt. Missing reason is `unknown`. Duplicate request IDs receive
the cached exact decision/response (also across resume generations) with no second decision mutation;
changed duplicate content is flagged. An absent input member is logged/flagged and allowed without
an `updatedInput` override—no missing original is fabricated as null or an empty object. Initialize's
pending-permission redelivery uses the same broker. MCP elicitation,
user-dialog and unknown controls are retained/escalation-needed, **not blindly approved**; output
drains continue. Intrinsically allowed tools and managed/hard policies may resolve natively;
no allow-list does **not** prove every tool call asks. Native denials/tool errors remain receipts.

## Durability, feed and next-unit seams

One async writer owns stdin. Independent byte readers continuously drain both stdout and stderr,
even with zero subscribers. Complete stdout frames are indexed with sequence, generation, arrival
time and raw byte offsets; malformed/unknown frames remain visible and do not stop later approvals.
Frames up to64 MiB are parsed (33 MiB fixture proven); larger frames are disk-spooled **in full**
and visibly `unsupported_frame`, never a prefix mislabeled complete (65 MiB fixture proven).
EOF retains an unterminated tail. Stdin intent, pipe-write evidence, exact native echo, lifecycle,
results, EOF and exit are separate durable records. Native PID exit is published even if a descendant
still holds an output pipe: state/owner are `exited_draining`/`draining` and the UUID lock remains held
until both drains reach EOF, then owner becomes `gone`. No timer kills the descendant. The host does
not import an SDK's 1 MiB buffer
or 60-second control wait. Subscribers pull the committed index; no viewer is a blocking tee and
there is no bounded raw-record eviction. On disk/index failure, state reports `infrastructure_error`,
withholds new input/durable-acceptance claims. Pipes keep draining where possible and count lost bytes;
channels pause and retain their unread suffix, with unknown loss if the native output disk was full.
Neither is called silence or retried. The session's one writer never ends on it: a failure while it takes
any item, a close's own writes and an uncertain write's evidence included, marks the session the same way,
and a close it took is never re-attempted. A close that does not end input (revoked, its `end_session`
withheld, or failed before its `stdin_closed` committed: on channels `stdin_closed` follows the `end_session`'s
write, so a close is journaled as ended only once input has) returns the session, at once, at its release or
at adoption, to the readiness its facts warrant by adoption's `restored_state`, never simply to `ready`: a
launch-blocked session stays blocked (clarifications 146–147, H1). Once storage works again, `clear_infrastructure_error`
releases it with the gap journaled (above). Raw records contain **full private tool inputs**; do not publish them.

**One transaction per read.** Each stdout or stderr read is fsynced first (appended by the host only on
pipes; channel files are written by the CLI); then everything
it produces (its frames' events and cursors, receipt/control/permission/incident updates, the session
record written once) is one SQLite transaction, committed before the next read (`Store.batch`); one
stdin write's evidence is one transaction too. Under group sync (line R2, below) the transactions are the same:
a channel read takes the bytes there with no sync of its own, and its commit (with the channel bytes of the session a
barrier acts for) is synced by the Syncer's next log round, before anything it decided is written to a CLI or told to
a caller (its session record only when it changed beyond the volatile keys). A host crash before that commit leaves the read's bytes
retained and unindexed: pipes reconcile them as `raw_reconciliation_gap`, while channel output is
parsed from its committed checkpoint. A storage failure
inside a read rolls all of it back (never half a frame's projection), marks `infrastructure_error`, and
its pipe bytes become the gap `clear_infrastructure_error` indexes, while channels rewind without
an output gap; a cursor handed out inside a rolled-back
read never names a different event later, and a hook or permission answer it queued for the writer is retired with it,
in either sync mode (`restore_committed`; clarification 145): the writer skips it and nothing resends it, so the CLI
never gets an answer whose decision and intent rolled back, and the request is left to its existing recovery (the
channel rewind reads it again; on pipes the gap's readback redelivers it). The host keeps an in-memory copy of the committed session
records (`Store.cached_sessions`: filled once at start, after the store's migration and before
reconstruction): a record write enters it only when it commits (a batch's records at its commit), a
failed record write or any rollback drops it (the next read decodes the table again), and readers get
fresh copies, never the cached objects. `list`, the 60 s orphan recheck and the restart/account-switch notice's
choice of Manager, and the observation ownership/switch inventories read it; `state` and other readers
still read the table. Result copies are rows
of their own (`results`: each native result's identity for duplicate detection, and a background
result's summary), written once and never
part of the session record. An ended session leaves memory once its exit is journaled (owner gone, no
durability failure): `state`, `list`, `replay`, `raw`, `receipt`, `control_receipt`, `release_input`,
`resolve_*`, `resume`/`reconnect` and follow-ups read its stored record, as after a host restart. That
release still runs if final Supervisor bookkeeping raises, so a later forget is visible immediately.
The `events_by_session` index lets per-session replay/incidents and a missing stream-end seed read
only that session's events. `stream_ends(sid,generation,stream,end)` is a rowid table, forgotten with
the other per-session tables. Each offset-bearing event advances its nondecreasing end in that event's
transaction. A small `meta.stream_ends_through` event watermark detects a pre-U4.1 writer: a later event
head invalidates only these derived ends, so the next gap check seeds them again rather than inventing
a gap over already indexed bytes. A lowered head after forget does not invalidate other sessions' ends.
Startup checks each stream by primary key; only a missing row runs the old per-session stream aggregate,
then persists even a zero end. First activation (or the first start after an older writer) fills that
small table once; subsequent starts do not revisit already indexed stream history.
An older store without the session index builds it once and moves old records' result
copies into rows (fresh-copy timings below), journaled in `meta` and `service.log`.

`task_inputs` retains every matching assistant tool-use and task/run lifecycle frame's sequence,
including sidechains and Agent scopes, in that frame's native-read batch. A per-generation coverage
sentinel makes a missing key authoritative only after complete coverage: new generations start covered;
an old or partially indexed generation back-fills lazily in one batch on its first lookup, never at
startup. An unindexed append (including an older host's) invalidates coverage; an unavailable index
uses the original scan. Raw-input deduplication, first-frame cursors and all task-proof reasons stay
unchanged. `forget` removes both the frame pointers and coverage with the session's other rows.

### Call timings for the usage ledger

For each primary model call `CallTimings` (`call_timing.py`) keeps the read arrival times of three frames
the host already parses: the CLI's `system/status` `requesting` (request start), the first
`content_block_start` (first output) and `message_stop` (stream end), plus `message_start`'s native
`ttft_ms`, keyed by `api_message_id`. At `message_stop` it appends one JSON line to
`<state>/call-timings/<UTC date>.jsonl` (0600; outside `host.sqlite3` and its transactions, never
fsynced); `usage_db build` loads it ([Counting and rates](usage-db.md#counting-and-rates)). It changes
nothing a session sends or receives and never raises: a line that cannot be written is dropped, and so is
a call with any frame a channel reader found already written when it started or rewound (adoption,
`clear_infrastructure_error`), because that read time is not the frame's. Native Agent child frames are not
timed. Old days' files stay; removing one loses only clocks not yet loaded.

### Durable conversation rows (prepared; operator activation remains gated)

The same private `host.sqlite3` also holds display-row structure and raw-frame witnesses, not prose
bodies: `rows`, `row_parts`, `row_keys`, `row_diagnostics`, `row_incidents`, `row_sets`, plus per-session
`working_store` maintenance state. Streamed text/thinking/tool-input witness lists live in `row_parts`, not growing
copies in `rows.body`; row reads hydrate only that row's still-active lists, and `SqliteRows.collect_parts` removes
superseded entries using `SqliteRows.decode`'s exact active-list predicates while keeping active/interrupted lists and
counts intact. In file mode, the Projector seeds readable non-tombstoned legacy sets (including complete idle sets)
into `rows.sqlite3` and supplies bounded 61,440-byte candidate and legacy-replacement proof pages over `_Link` so
`Host.maintain_working_store` deletes obsolete legacy tables (`row_sets` last) and retires finalized content-block
deltas via `Store.retire_stream_batch` while keeping starts/stops, finals, coalesced `system/thinking_tokens` notices,
and all operating events intact. Replay surfaces schema-1 `retention` coverage and local revisions; row answers expose
`source_revision` and `source_complete`; retired individual cursors raise coded `event_not_retained` and missing raw
files raise coded `raw_unavailable`. New permission and incident writes use compact canonical v2 storage (`request_ref`
instead of duplicated `request_raw`), while historical v1 rows stay readable until whole-conversation `forget`.
One shared `RowProjector`/`project_through` interprets the log for both the live writer and backfill.
Every host append passes the synchronous rows hook, inside the existing native-read batch (or one
append batch outside reads); rows derived there commit with its raw events. A storage failure rolls
the whole read back. A projection-only failure rolls back to its SAVEPOINT, reloads the backend's
in-memory state and marks that set `unreadable` in the same transaction, so raw events still commit.
Row `seq` is dense from zero **within each scope**, permanent across process generations; `ordinal`
is arrival order across scopes. `changed`/`body_changed` are durable global **event** seqs.

Each row-family response includes `epoch`, `status`, `built_through`, `counts` (scope → row count),
and `as_of`. The last two watermarks are numeric global event seqs, not cursor strings: built_through
is the consumed prefix, as_of the newest committed event of this session when the synchronous read
answered. No await splits a reply's reads. The backend's internal built_through property converts its
stored number to `identity:seq` for replay; this does not change event cursor semantics.
Epochs are durable `rows-…` identities; `complete|queued|running|unreadable` records ownership/availability.
Absent rows answer `epoch:null,status:"queued",built_through:0,counts:{}`; a consumer falls back.
Only a complete set is current. An append projects a complete set only when an indexed range of at
most 251 entries proves at most 250 events remain (global seq differences are not event counts).
Otherwise it queues the set in that same batch and wakes backfill; no old-log catch-up runs inside
the append. While queued/running the live writer appends raw events but never projects them, and
only backfill does. An unreadable set retains a short `reason` and `at` (epoch seconds) in its own row;
appends still commit raw events, and backfill never retries it. A new session starts complete and empty.

`rows` returns `{rows,epoch,status,built_through,counts,incidents,incident_count,as_of,has_more,
next_from_seq}`. Every row includes `scope`, `seq`, `ordinal` and the projector's structure/witnesses.
With no selector, it returns the last `limit` rows of the named scope (main when absent).
`from_seq` is an inclusive scope position, with forward pages; if has_more, next_from_seq is the next
scope position, otherwise null. `by_origin` selects the exact creating event cursor (optional scope
filters it). The three selectors `from_seq`, `by_origin`, `agent_window` are mutually exclusive.
`incidents` is independently paged, at most 100 from incident_offset, with the full incident_count;
advance incident_offset by the returned count until that total is reached, even if rows are empty.

**Agent windows use another coordinate, never scope seq.** `agent_window:[lo,hi]` selects every
`agent:*` scope in global ordinal order with **exclusive** bounds `lo < ordinal < hi`. `lo` may be
-1, `hi` may be null (to the tail). Absent scope includes all agents; one explicit `agent:…` scope
filters to it; explicit `scope:"main"` is contradictory and refused. Window replies have
next_from_seq:null; when has_more, `next_after_ordinal` is the last returned ordinal. Continue with
`agent_window:[next_after_ordinal,hi]`. This loses or repeats no rows across interleaved scopes.
The `(sid,ordinal)` index bounds the read to that window, rather than replaying the conversation.

On first open, migration registers `row_schema:1`, seeds queued sets using the session-events index,
and journals `migration_rows` plus one service-log line; it does not build rows on the startup path.
Startup inventories `sessions` plus `row_sets`, excluding sid `''`, and seeks `MAX(seq)` once per known
conversation instead of grouping every event. Tombstones and conversations without events seed nothing.
It requeues a complete set left behind its log by an older host, without changing epoch or positions.
Unparseable or unusable row-set metadata becomes that set's persisted `unreadable` status with a short
reason and timestamp in the detecting batch, using the full empty metadata shape. Raw events and stored
row witnesses are retained. Requeue never turns `unreadable` back into `queued`. There is no rebuild verb:
removing that sid's `row_sets` row lets the next start seed a fresh queued set. A full offline re-projection
also clears that sid's other five derived row tables (not events or raw files), so old keys/positions
are not reused.

`Host.backfill_rows` starts after the supervisor and stays alive, waking whenever an append queues a
set. Its in-memory queue refreshes on wake, not by rescanning event history each round. It walks sets
round-robin, live sessions first, one page per set per round: at most 250 events and a named host
`ROW_SLICE_MS = 20` elapsed target, checked before each page/event with 10 ms reserved for the FULL-sync
commit/checkpoint (`ROW_COMMIT_HEADROOM_MS`), not an assumption that committing is free. At least one event advances
even if that event or the page read alone spends the work budget. The task freezes the retained startup heap
into cyclic GC's permanent generation after bind: reference counts still free replaced acyclic records and
new cycles collect normally, without re-walking the old record cache during every full GC. Task exit unfreezes
it; no full collection or startup scan is added. Each page is one transaction; eight
zero-delay loop turns **between** pages let socket accept/read/dispatch/write finish so list/state/Send
keep running. Tombstones are rechecked before every page; a deleted set is never recreated. The page
that reaches the tail marks complete with its rows and watermark. Interruption resumes at built_through.
A failed page rolls its projection back to a SAVEPOINT and persists `unreadable` in that same batch;
other sets continue. This status survives restart; there is no automatic rebuild/retry path.

Health advertises the four methods, `row_schema:1`, and `rows_backfill:{status,error,remaining_sessions,
unreadable}`. Backfill status is idle/running/complete/failed; a task-wide failure names
its exception class and message (cropped to 200 characters) in error, otherwise null. Complete means
no queued/running set remains, not that unreadable sessions were silently accepted or the task ended.
remaining_sessions includes those not complete;
unreadable lists execution IDs (a set's own watermark is its `built_through` in the row verbs). These answers
come from in-memory counters/maps filled once after startup requeue and updated only after an outer
`Store.batch` commits, including row-set replacements and forget/junk deletions. A rolled-back batch
never publishes its changes; health does not decode every row-set body on every call. The pane reads
complete rows first, cold-opening at the newest page; missing/building/unreadable rows or an older host
use the same full forward replay from event zero. That fallback retains its two-second budget and
continuations, 32-index LRU and aggregate summary-byte eviction, but no per-conversation refusing bound.
Native transcripts retain their own reader limits. Operator activation/restarts remain gated;
never start a Host on a copy containing real records (reconstruction can schedule real recoveries).
The offline proof tool reads an already-backfilled backup copy and raw files read-only:
`python3 scripts/claude_rows_compare.py dump --store COPY --raw-root RAW --source replay --out REPLAY`
and the same command with `--source rows --out ROWS`, then `compare REPLAY ROWS`.
Both dumps must use the same copy; they contain private previews and belong under `/tmp/opencode/`.
The rows source loads stored structure, parts, diagnostics and agent attribution through the same pane
wire/body renderers, without replaying the projector. It refuses absent/building/behind row sets.

Health also adds `load:{loop_lag_ms_max_60s,rows_behind_sets,rows_behind_events,startup,wal_bytes,free_bytes,sessions_held,sessions_running}`.
`sessions_held` counts the sessions the core holds in memory and `sessions_running` those whose native process has
not exited (no store read); the minute vitals log (`oc.sh vitals`, `docs/vitals.md`) records them.
`rows_behind_sets` counts queued/running sets only, never unreadable sets; `rows_behind_events` is the
exact number of their session events after each set's watermark. It counts indexed per-session suffixes
once at open, then updates over newly appended or projected ranges and bounded forget deletions, never
subtracting global sequence numbers or recounting history on each health call/backfill page.
The serve-owned 1-second ticker measures how late each wake fires; the lag field is the maximum over
the last 60 seconds (zero before a sample). It observes only, never kills, restarts or gates work.
`startup` carries this process's exclusive `store_open_ms`, `migrate_ms`, `reconstruct_ms`,
`stream_ends_seeded` (committed new stream-end entries in reconstruction: zero on an ordinary start),
`reconstructed` (records walked) and `finished_skipped` (finished records skipped; tombstones are not counted).
`bound_at` is exactly the existing bound start receipt's `observed_at`, in epoch seconds; a later ready
receipt does not replace that instant. These are phase timings, not a claim that they sum to all launch
overhead. The first start after the stream-end schema/older writer may seed it once; later starts do not.
WAL size comes from a file stat (zero if absent), free bytes from the root filesystem's available blocks;
an unavailable filesystem stat is null, never a new health failure. Older consumers ignore the new block.

U04 extends `NativeSession.project/control`, `Host.dispatch/launch`, Store projections and one
`Supervisor`; existing raw/result/control evidence and same-UUID locks remain authoritative.
Results retain input UUID(s), origin, result_index, text/errors/denials, generation and raw cursor.
Any primary result naming a Send or steer completes that input, including a task-notification
wake turn that absorbed it; origin still governs background incidents and recoveries, unchanged.
Internal recovery-action receipts keep their existing user-origin-only completion rule and are
not released by stale-input reconciliation.
Each completion journals `input_settled` with the result cursor. At native idle with the primary
turn closed, no queued turn, pending native request or wake turn due, a model-delivered steer's
exact echo or a native `started`
cursor before that same generation's closed result proves an unmatched hold stale, not completed:
`input_stale` journals those cursors, the receipt says `status:stale`, `effects:uncertain`, and it
no longer counts as pending/busy or blocks a guarded restart. Automatic reconciliation never
releases a just-sent/not-yet-started input on mere idle, an ordinary Send's acknowledgement or
elapsed time. Reconstruction applies these same pending-receipt/evidence
rules to already-stuck entries, without replay or resend; no manual receipt repair is needed.
Exit0 without a matching result or stale proof becomes
`uncertain`; unknown ownership never authorizes a second writer. **A receipt is not task acceptance.**
The pane consumes `replay/subscribe/raw/tool_snapshot` and deliberately reconciles partial/final/history
identities; host diagnostics are not evidence of model-facing output. Its independent server enforces
exact registered Manager role/UUID/current-generation before any browser mutation. Receipt reads can
recover old scoped generation/UUID after pane restart without adopting a writer or requiring an old
opaque view handle to survive. Post-acceptance response/size failures are uncertain, never pre-write
refusals; reconcile that same operation ID.

To stop an owned fixture, explicitly `close_input`, verify native `owner:"gone"` and exit evidence,
then end that host using its verified PID/start witness. There is no automatic service restart/stop
or safe "kill everything" command. Stopping a host with live CLI processes can leave uncertain
ownership/effects; never treat a disappearing pane/socket/PID alone as permission to replace them.

## Catalog, questions and the Reader

The host's read side, built on branch `host-architecture` to contract rev 1 (Workflowy [ap:HHYXMF]); each line fills its own sub-heading when it lands.

### Line F · rig and guards

- **What the host's thread spends its time on** (`claude_headless/metrics.py`, attached through K0's hooks): `health` carries `verbs` (per verb since start: requests, errors, lost replies, total and largest time from the parsed request to the written reply, latency buckets with p50/p99, largest and total reply size) and `slow_steps` (every event-loop step that held the thread 50 ms or more, named by coroutine, by the verb its connection was answering and where it suspended; the thread's busy fraction). `oc.sh claude health` prints them as a table (`--json` for the raw fields), and below it line B's Reader from `health.reader`: what it was handed and refused, answered, cut and dropped (the front door's requests never reach the verbs table). Observation only; cheap enough to leave on.
- **The scale rig** (`scripts/claude_rig/`): a scratch host on its own state root and socket under `$TMPDIR`, isolated from everything live as the suite's `conftest.py` is, launching stand-in agents (`agent.py`) through the ordinary launch path on the channels transport; they replay today's measured frame mix and send hook and permission callbacks. Each mode runs in the background through `CLAUDE_RIG=‹mode› CLAUDE_RIG_OUT=/abs/dir bash scripts/run_tests.sh scripts/claude_rig/test_rig.py` (the ordinary suite skips them): `w1` (150 streaming for 10 minutes, started together) and `full` (a 100,000-record history cloned read-only from the live store's record shape by `clone.py`, 500 stand-ins in today's live role mix, 200 callers replaying the mix of reads after lines C and D from `callers.py` (each converted caller asks its question, and the App's Programs list follows its held rows, filled once before the load; each row names its source), then a warm restart with every stand-in running: B1–B7 and B9). The host measured is a git ref's extract (`CLAUDE_RIG_HOST_REF`, default `HEAD`), so another branch runs on the same rig unchanged; `CLAUDE_RIG_READER` and `CLAUDE_RIG_ROWS` set its Reader switch and rows mode, and `CLAUDE_RIG_SPLIT=1` divides W1's busy thread into commit sync, commit CPU, raw fsyncs and the rest (and fits a read step's F + c × frames); `CLAUDE_RIG_SYNC` sets R2's sync mode. `crash` and `powercut` kill the host (and, for a power cut, every stand-in) mid-stream and count, from the stand-ins' stdin logs and the store, every Send acknowledged without a receipt and every delivery made twice. `b10` is B10: the full rig's history and 500 stand-ins on a host started with the Reader on, then the whole load while line B's four failure cases (`scripts/test_claude_reader_kit.py`: the Reader stopped, frozen 60 s, flooded, fed slow and abandoned callers) run in turn, B1–B6 per phase, every verb at the callers and the Reader's work by caller kind (count × quiet cost), and the write-ahead log 30 s after (`CLAUDE_RIG_HOLD`, `CLAUDE_RIG_FREEZE`, `CLAUDE_RIG_FLOOD` shrink it for a smoke), then the callers alone (`readers_only`). The rig counts the whole Reader (`health.reader.cpu_s`, `rss_mb` and `processes`; `/proc` of its pid on an older host, the source named). `b10` and `reader` judge B3–B5 at the host, per phase and kind: the host's own `answer` stage from `health.reader.stages` plus the accept a one-thread probe in its own process measures against the scratch host's per-request trace (`CLAUDE_RIG_TRACE`, on by default), beside what the callers saw and the host's `drain` (`at-host.md`; a host without stages is judged at the callers). The mix's callers run as the real ones do (`CLAUDE_RIG_CALLERS_SHAPE`: `processes` by default, the App's kinds as threads of one process and each script caller a process of its own; `threads` is the old shape). `b10` also stops and freezes line B's door where the host's `health.reader.door` names one (`door_stopped`, `door_frozen`, `door_recovered`; otherwise "no door on this host"). `reader` profiles the Reader on the same rig: inside every Reader process (`host_main.ReaderProfile`, one file each, the query processes' tables merged: per call kind the queue wait, wall, CPU, SQLite, JSON decoding and encoding) and from `/proc` (its threads' CPU, context switches and the futex words they block on), under the load, with the callers alone, then the same calls at 1, 2, 4, 8 and 50 callers and the App's live poll from 8 tabs against one. `bash scripts/claude_rig/before_main.sh /abs/out [REF]` is §11's before-main run: `w1`, `full` and `b10` in each rows × sync mode, then `crash` and `powercut`, then the cost proofs, all on one commit, one run at a time, waiting for a free machine and noting any overlap (`summary.md`, with each `b10` run's at-host table). Results: `scripts/claude_rig/BASELINE.md`.
- **The clock-free cost test** (`scripts/test_claude_cost_reads.py`, in the ordinary suite): reads on synthetic stores of 5,000, 100,000 and 500,000 records, counted in SQLite VM steps and the host code's own Python events; a case is one line in `CASES`; §8's sparse window and large selection are walks in `WALKS`, every page metered (`check_walk`); v1 goes through the host's dispatch on a stand-in core with the Catalog attached and every fixture store carded, so it measures the path the host answers from; a scanning read still to fix is a strict known failure. `scripts/test_claude_cost_passes.py` holds each clock pass and the start to the same work at 1,000 and 100,000 records (B8), on finished records whose journal tables (observations, controls, receipts and watch notices among them) grow in the live store's proportion. `scripts/test_claude_rules_bite.py` proves the guards bite (one copy of every rule; the read and walk bounds).

### Line A · store and cards

Table `cards` (`scripts/claude_headless/catalog/`): one row per decodable session record, written by the store's
`record_hook` inside that record's own transaction, in a savepoint, so a failure in deriving a card never fails the
record write; the session is repaired by the next background step. `catalog_meta` holds the change number (`version`),
the store token, the rules version, the rowid watermark and the rollout switch (`reader`). An activity-only change is
coalesced: written with the next other change, or by the first write a second or more later. The live fields
`Host.state` adds ride on the card and are touched when they change with no record write. They are one core's memory: a
restarted core clears the ones its predecessor left (listed in `catalog_meta`, never a scan) and restages what it adopts.
The store token is issued again when the store's own `meta.store_epoch` has moved since the Catalog recorded it (after
a machine crash every follower resyncs once), and the token and the reader switch are committed through `Store.commit()`
while derived card writes commit directly ([ap:BQKQDF] 77).

A first build, a repair after another writer (rows past the watermark), and a restage after a rules change run in
background steps of about 12 ms, never at start-up. Each step is one transaction, and its progress (a pass's position,
a finished pass, a repaired stale card) counts only once it commits: a step that fails, its commit included, is done
again whole, so no rolled-back card is skipped or vouched for. Until every record has its card, `health` does not announce
`catalog` or `questions`; `state` answers from the old path, and `list` and `program_activity` are answered when the
build completes (they wait for it; nothing reads the whole store, [ap:BQKQDF] 116). Its state is
`health.catalog_state`.

From cards: v1 `list` (today's rows, paging and cursors), `state`, `program_activity`, and the six questions (§4 of
contract [ap:HHYXMF], with rulings [ap:BQKQDF] 38–52). For `list`, one key (`role`, `socket`, one program,
`execution_ids`, `live`, `all`) pages straight off its index; a window, or a union of two or more keys, walks a plan
built on its first page and cached under the cursor (a window's from four index probes, a union's from the keys' own
indexes), so each later page costs its own rows ([ap:BQKQDF] 107). A window, the
`fault` set and quota candidates are answered from their indexes, never by a scan. `quota` answers by login: for each
login identity its 4 newest frames across all its epochs, for each identity-less group and the legacy group its own 4,
bounded by logins and never refused for group count ([ap:BQKQDF] 78). Proofs: `scripts/test_claude_catalog_*.py`.
Live-store check, read-only: `python3 scripts/claude_catalog_compare.py --scratch ‹empty ext4 folder›`.

### Line B · the Reader

Reads run in a separate process, so a read cannot stall an agent (`scripts/claude_headless/reader.py`,
`frontdoor.py`, `catalog/waits.py`; tests `scripts/test_claude_reader_*.py`).

- **The processes, one command line.** The core (the only writer), the fork parent (`comm` `claude-forker`) and the
  Reader's processes, all the fork parent's children: its front (`claude-reader`), N query processes (`claude-rq-0`
  …), one bulk process (`claude-rbulk`) and the door (`claude-door`, below); every pid is in `health.reader`.
  `claude_host.py serve` forks the fork
  parent before `Host(...)`, while the process is single-threaded: it keeps the modules imported by then (the running
  host's own code; no Reader process reads a module from disk) and holds only its stdio, its control socket and one
  pidfd per child (the inherited host-lock descriptor is closed, never unlocked). Every child ends on end-of-file from
  the core, a warm restart's `os._exit` included. The fork parent owns each child by its pidfd until it has ended,
  whatever the switch or a restart did meanwhile (Audit 3 F1, clarification 142). At the core's end it kills every
  door at once, so the socket is free at once. It gives every other child `reader.END_GRACE` (2 s, twice the front's
  own 1 s for what it has in flight) to end by itself, then kills any still there: a frozen one cannot see that end,
  and `service.log` names it. So no process of a gone core keeps the listener or a read snapshot. Stop a scratch one
  only by those pids.
- **The switch.** `claude_host.sh reader on|off|status` (verb `reader_switch`), answered inside the core, stored in
  `catalog_meta.reader` (`catalog.set_reader_mode`), applied at once and read at the next start
  (`catalog.reader_mode`); nothing switches by itself and there is no fallback onto the core. Off is every host's
  state until the operator turns it on; a scratch host's hidden `--_reader on|off` overrides it at start. An in-process
  `Host(...)` (no fork parent) attaches no front door, no Reader and no `health` key. A fork parent that could not be
  forked leaves the host running without a Reader: `health.reader` says `state: failed` with the `error`, and the switch
  is still stored for the next start.
- **The hand-off.** With the Reader on, the front door hands every Reader verb of the contract's table (§6) to the
  Reader with one non-blocking `send_fds` and returns; it never waits. `list`, `state`, `program_activity` and the six
  questions go only while the core's Catalog serves (every record has its card; during a store's first build the core
  answers them as with the Reader off), with the core's own Catalog context (its clocks and cursor scope at that
  moment); every card touch (`attention`, `collecting`, `resident`, `settled_at`) is committed by the end of the core
  step that made it, so the committed cards are the whole answer: the Reader runs `Cards.answer` itself on its read-only
  connection, so its bytes are the core's. When the Reader cannot take it (starting, restarting, frozen, gone) the
  caller gets `{"ok": false, "error": "ReaderUnavailable"}` at once; bytes after the first packet get `one request per
  connection`. A handed-off connection stays the Reader's: a later packet on it, a Reader verb or a core verb alike,
  gets `one request per connection` and the connection is closed.
- **One pass per connection** ([ap:BQKQDF] 133). A host with a front door accepts each connection in one pass of its
  loop (`FrontDoor.listen` takes over the reader of `Host.serve`'s listening socket): the uid check and, when the
  whole first packet is already there, that packet read exactly and routed in the same pass, handed off, answered at
  once, or `Host.connection` started with it already read (`first`), so a core verb is dispatched in the next pass. A
  packet not there yet takes today's path. asyncio's own server took five passes before the front door, and on a busy
  loop each waited behind everything queued ahead of it. `health.reader.accepted` counts `in_pass`,
  `handed_in_pass` and `read_later`.
- **The door** (DECISION [ap:QEPPTB]). While the Reader is on, a door process accepts beside the core on the same
  listening socket (the core sends it the bound socket, and again to every new door): each connection goes to whichever
  accepts first, the idle door nearly always, so under load a read never waits on the core's busy loop. The door
  admits a connection as the core's accept does (`frontdoor.first_packet`: the uid check, exactly one packet; one not
  all there is waited for up to 1 s, then passed on unread), hands a Reader verb straight to the front over a channel
  the core brokers (the same hand-off; a Catalog verb while the Catalog serves, with the context it computes from the
  core's anchors), and passes every other verb, and any verb while it has no channel to the front, to the core with
  one `send_fds` and its packet read (`FrontDoor.door_passed`). It refuses trailing bytes (`one request per
  connection`) and what the front cannot take now (`ReaderUnavailable`) itself. It holds no store, session or lock; a
  stopped, frozen or crashing door strands only the connections it holds at that instant, and the core accepts
  everything else. `begin_shutdown` shuts the shared listening socket down first (every new connect refused at once,
  whatever the door's state); at the core's end the door closes its copy, and the fork parent kills every door still
  there (a frozen one, a replaced one too) by its pidfd at once, so a next host's probe finds the path free. A scratch
  host runs the Reader without it with `CLAUDE_HOST_READER_DOOR=off`.
- **The Reader.** No two query workers share an interpreter (the contract's §6 as amended, DECISION [ap:SH1LT7]: 16
  threads in one process convoyed on the interpreter lock). The front is one thread and one loop and reads nothing
  itself: it takes the hand-offs, queues them (256 waiting, then `ReaderUnavailable: busy`), gives each to an idle
  query process (`inventory by all` to the bulk one) over that process's own socket pair, whose two ends the core
  hands out when either side starts, and sends the bytes it answers. Each query process (N, `QUERY_PROCESSES` 4; a
  scratch host's from `CLAUDE_HOST_READER_QUERIES`) and the bulk one is exactly one single-threaded worker with its own
  read-only, query-only, autocommit connection. Each verb runs the core's own function in one short read transaction,
  ended before a byte is sent. A statement is cut after 200 ms of its own SQLite work (7 million steps, counted, never a
  clock: `StatementCut`). Replies go out through the front's non-blocking sender; a caller that stops reading, or sits
  idle after its reply, is dropped after 30 s. A query process that crashes mid-answer costs that one caller
  `ReaderUnavailable` (`the read process answering this request ended`), one silent for 30 s the same (`… is not
  answering`); nobody else notices. Each process is restarted on its own backoff from 1 s doubling to 30 s; `start`
  waits at most 5 s for all of them before the public socket binds, and the host starts either way.
- **Held callers.** `subscribe`, and the contract's §7 `since`/`wait` on `session`, `changes` and `rows_changed` (V is
  the session's card version, the store's card version for the keyed question, the rows' own `changed` stamp), hold a
  connection only, in the front: one `PRAGMA data_version` watcher every 20 ms, re-asked at most 20 times a second by
  a wake given to an idle query process ahead of the queue (one left unanswered for 1 s goes to another); a caller that
  hangs up is dropped at once. The first look runs the ordinary answer, so a malformed hold is refused at once, never
  held. Found: the ordinary answer; at the end of `wait` (at most 60 s): `{changed: false, version}` (the version
  the question's answer is complete through: the caller's next `since`). A keyed `changes` wakes only for a card
  matching its key. At most 1,024 held (`subscribe` beyond: `busy`; `wait` beyond: answered at once). `since_wait: 1`
  is announced only while the Reader is on; with it off both are refused.
- **In `health`:** `reader_handoff: 1`; `reader` (`mode`, `state`, `pid` (the front's), `fork_parent_pid`,
  `restarts`, `query_processes` (N), `queued`, `held`, `running`, `sending`, `in_flight`, `handed_off`, `refused`,
  `answered`, `busy`, `lost`, `stuck`, `dropped`, `later_refused`; `processes`, one row per Reader process (`role`,
  `slot`, `state`, `pid`, `restarts`, `attached`, `busy`, `answered`, `cpu_s`, `rss_mb`), and `cpu_s` / `rss_mb`
  summed over them; `state: failed` with `error` when the fork parent could not be forked); `since_wait`. A request the
  front door takes never reaches the metrics timer: these are its counts. `handed_off`, `refused` and `in_flight`
  count the whole read path, the core's hand-offs and the door's; `reader.door` is the door's own (`state`, `pid`,
  `restarts`, `accepted`, `to_reader`, `to_core`, `stranded`, `held` now, its `refused`, `late`, `dropped`,
  `listening`, `attached`, `beat_age_s`, `cpu_s`, `rss_mb`), read from a page of shared memory the door writes.
- **Where a read's time goes:** `reader.stages` times every answered request, per kind (its verb; `inventory_all` on
  the bulk process), from the front door's `take` to its caller hanging up, as counts in the buckets of `bounds_ms`
  for each stage of `order` (`reader.STAGES`: `door`, `flush`, `transit`, `queue`, `to_worker`, `run`,
  `from_worker`, `send`, `drain`, `answer`, `total`), cumulative since the core started; a held request is counted
  in `held`, never timed. `answer` is the host's own time for one request (`take` to its reply's last byte
  written); `total` adds `drain`, the caller's own receive. `reader.stage_summary(stages, before)` gives each stage's p50 and p99, or a phase's own from two
  readings. What no host stamp sees is the caller's connect until `take` (the core's accept and first packet) and the
  caller's own work: a scratch host started with `CLAUDE_HOST_READER_TRACE=‹folder›` writes every request's stamps
  and caller pid there, to be matched with a caller's own.
- **Seams for line R1** (its contract's R1.10): `reader.child(host, name, 'module:function', comm=…)` keeps a second
  kind of child of the fork parent alive with the Reader's life (its `describe()` is `{state, pid, restarts}`, also
  under `health.reader.children`); `catalog.set_rows_ready(fn)` makes a held `rows_changed` ask `fn(store, params,
  since)` (the Reader worker's read-only store stand-in); `host.reader.watch_file(path)` adds a database whose
  `data_version` wakes held callers; `reader.StatementBudget(db)` puts the same per-statement cut on any read
  connection.
- **The client.** `client.unpack` is the one wire decoder for sync and async calls, preserving the canonical `{code, message, extra}` object on `HostError` and `ReaderUnavailable` (`client.ReaderUnavailable`, a `HostReplyLost`, so an unchanged caller reports UNKNOWN): a required
  call (`connect_wait`) asks again under the connect-wait rules, an observer makes one attempt. The question helpers ask
  the question first and answer the old way only on typed `unknown_method` or `questions_not_ready` (during the Catalog's first build); `question_refused` re-raises as `QuestionRefused`.

### Line C1 · seats

### Line C2 · views and tools

### Line C3 · History and usage

### Line D · the App

### Line E · core hygiene

The core's own work grows with what is live, not with what it keeps. **The agenda** (`agenda.py`, table `agenda`,
contract §9) holds one entry per journal row that still owes the clock or a start something: `recovery` (open
recoveries), `quota_episode`, `notice` (Conductor notices due), `observer_publish` (reports to publish), `watch`
(armed registrations), `retirement` (an observer owner's retirement in flight, owed to the start) and `transition`
(an operation row whose restart or switch may still be physically pending: the start's admission,
`host_start.start_admission`, reads those rows and the ones written past the agenda's position, each by key, never
every operation row; with no such position it reads them all, as before). Each entry is derived from its row by one
rule (`agenda.derive`) and written where the row is written, in the row's own transaction; rows another process or an
older host wrote are found by rowid (`meta.agenda_through`, which names the kinds it was derived with) at the next
`due`, and a new or dropped table, or one derived with other kinds, is rebuilt at start. `health` announces `agenda: 1`. **The clock passes**
(`Supervisor.tick`'s recoveries, `QuotaWake.tick`, `ConductorNotices.tick`, `publish_observer_reports`, the watch
coordination's registrations) read `agenda.due(now)` and live sessions only; the orphan recheck and `resume_forgets`
read the cards' `ownership_unknown` and `forget_pending` indexes while the Catalog serves, and the watch directory, the
quota wake's Manager and the switch inventory read by key (the cards' role and unsettled indexes, exact gets).
**The start** walks by index: every card not settled (`rules.start_settled`, the record-only half of
`finished_at_start`), what the agenda names, and what another writer touched (the Catalog's pending repair range,
`Cards.start_basis`; a card whose record was rewritten unchanged follows its rowid, so that range is empty after this
host's own run). A restage for a line A body or derivation bump walks by index too: line E's stamp
(`catalog_meta.start_settled_stamp`, the derivation the cards were completed under and `rules.START_SETTLED_VERSION`,
written once the cards are complete) says `start_settled` did not change. During a first build, a restage whose
`start_settled` changed (the stamp is then dropped until the restage completes) or that nothing vouches for (a forced
rebuild, another host's unfinished restage, records rewritten in place), or after an older writer, every record, as
before (`load.startup.walk` says which), each record read by its key and kept nowhere. A folder removed under a settled record
is marked at its next walk or write, not at start. `rows_backfill` no longer carries the per-conversation
`built_through` map. **Memory holds what is live:** no record is held at open, and nothing in production reads the
whole store. While the Catalog builds or repairs its cards, v1 `list`, `program_activity` and a login-expiry
recovery's peer choice (`Host.expiry_peer`) wait for it (`Host.catalog_built`; `health`, `state` and sends answer
meanwhile), and the card selections the core reads answer
from the cards that follow their records plus what the start's whole walk noted (`Host.start_noted`, dropped with one
`malloc_trim` once the Catalog serves). The old list path's inventory (`Store.cached_sessions`, the oracle's) is
filled only by a stand-in host or a test's mid-batch read. Under group sync the store keeps each live session's last
write (`session_cache`, line R2's record filter) and no other. The start's retained heap is frozen once the start is
done, in both rows modes (`StartHeapFrozen`), so a full collection never walks it. **The open reads no history:** the
result-copy scan runs once per store (`meta.migration_unit2_scanned`), the legacy row sets are requeued only inline at
their first registration, after an older writer or after a file-mode run, and file mode keeps no row counters. The
agenda's hook is `Store.journal_hook`, inside `Store.put`; its own commits, and the watch coverage's unchanged
refresh, are deferred under group sync. What the agenda remembers of a transaction (the rowids it derived at their
write point, the position it wrote) is taken on only when the store reports that transaction committed
(`Store.journal_commit_hook`), so a rolled-back write's rowid, reused by another writer, is derived like theirs.

### Line R1 · the row projection

- **Two modes, read once at start** from `meta.rows_projection` (`inline` when absent). `rows_switch` (`to: inline | file | status`, reached as `claude_host.sh call rows_switch`) stores the next start's mode, never this run's; nothing switches by itself. Each start writes the mode it runs in to `meta.rows_projection_running` before the socket binds, and every reader takes the mode from there.
- **Inline** is today's host, unchanged. **File**: the core installs no rows writer and starts no backfill task. The Projector (`claude_headless/projector.py`, `comm` `claude-projector`) projects the store's events into `rows.sqlite3` beside the store with the same projection code, one rows-file transaction per pass of at most 50 ms. The file is derived and droppable: delete it, with the host stopped or running, and the Projector makes it again in the background. Every conversation that has events gets its complete set back without a new event of its own: one with a legacy set as legacy debt, one born in file mode from an empty set. Live conversations come first, and no more than 64 sets catch up at once. Until all are back, `health.rows_projection.projector.backfill` says `running`, and a conversation not yet back is answered from legacy rows or `queued`. A rows file that is damaged, that names another store or `store_epoch`, or that is ahead of its store (a restored `host.sqlite3`) is renamed `rows.sqlite3.bad-<time>`, never deleted, never read, and made again. The core never waits on the Projector, at start included: it serves after an open that is bounded whatever the file's size, and its whole-file check (`quick_check`) runs beside the passes on a short-lived read-only thread, its verdict in `health.rows_projection.projector.check` (Audit 2's F1 and F2, WorkOrder [ap:P6XFH2]; clarification [ap:BQKQDF] 140). A forget asks it to delete that conversation's set first and waits at most 30 s. The fork parent forks the Projector from the core's own code as its second kind of child (`reader.child`), restarted with the Reader's backoff and listed in `health.reader.children`. A fork parent that could not fork leaves the Projector `failed` with its error. Only an in-process scratch host, which has no fork parent, starts it from disk, and `rows_switch to: file` on the live state root needs a core with a fork parent.
- **Reads**: the four row verbs answer through `projector.answer`, for the core and the Reader alike, each rows-file read under the Reader's per-statement cut (`reader.StatementBudget`). In file mode a reply comes from the rows file's set when there is one, else from the legacy set. Its `as_of` is the set's `built_through`: the reply is complete through it and holds nothing past it. A `complete` set more than 250 events or 2.0 s behind answers `queued`, so the App reads raw for that conversation until the set catches up. A held `rows_changed` asks `projector.ready` (installed through `catalog.set_rows_ready` when the module is imported), and the Reader's watcher follows the rows file, so a rows commit wakes it.
- `health.rows_projection` (file mode only): `{mode, next, projector: {state, pid, restarts, by, lag_ms, behind_sets, unreadable, backfill, rebuild, check, open_ms, set_aside, max_work_ms, max_commit_ms, …}}`, where `by` is `fork_parent` or `disk`. Contract [ap:8QQOSQ]; clarification [ap:BQKQDF] 72.
- **The read-only proof on a store that must not be written:** `python3 -B scripts/claude_rows_compare.py --file --raw-root ROOT (--sessions IDS | --sample N) --out-dir /tmp/opencode/NEW` opens the store read-only and has the Projector project those conversations from empty sets into a scratch rows file (a `rows_path` is refused inside the live state root). It then compares every page and scope of the four verbs with the inline rows, byte for byte except the epoch, and the rows file's pane rendering with replay.

### Line R2 · group sync

- **Two modes, one switch, read at start** (`claude_headless/syncer.py`; contract [ap:GVRRGJ]): `meta.sync_mode` is `inline` (absent: today's host, unchanged) or `group`; the core verb `sync_switch` (`to: inline | group | status`, reached as `claude_host.sh call sync_switch`) stores the next start's mode. Scratch hosts only: `syncer.start_override(mode)`, or `CLAUDE_HOST_SYNC` for a host built with a test launch builder (the rig's `CLAUDE_RIG_SYNC`). `health.sync` carries the mode, state, `store_epoch`, cycles, log and raw (channel-file) syncs, the barrier's wait and the tail's wake lag (histograms), the barrier's wait split by part for a writer's, a Send's and any other barrier (`barrier_split`: rounds missed, the covering round's syncs, the wake's crossing, the slowest few), the Syncer thread's syscalls by wall time (`syscalls_ms`) and the log rounds by phase and wave width (`log_round_parts_ms`, `wave`), the channel files (`channels`: synced for barriers, owed and at a clean stop; how many are read past what is durable), a control frame's reader wake (`reader_wake`: its path, and each way's crossing to the wake and to the reader's task running again), syncs on the core's thread by site (`core_syncs`; the inline ones also as `inline_syncs`, with their time), checkpoints (the core's own as `tail`), log bytes (`largest`, `restarts`), the record filter (`records`), a launch's new files and directories handed to the log round and each launch's parts by wall time (`launch`) and `durable` (each synced file's length at its last completed sync, relative to the state root).
- **What group mode changes:** the core's connection runs `synchronous=NORMAL` and `wal_autocheckpoint=0`. A channel file is read as inline reads it, with no sync on the read path (clarification 105): the Syncer thread (`claude-syncer`) is the tail, waking a reader that has caught up when a one-shot inotify watch (or a 50 ms sweep) finds its file grown. It wakes it when a 100 ms read-coalescing window ends, so one read and its fixed cost take the window's frames, and at once when the new bytes hold a control frame (a request, response or cancel) or a turn's result, so a callback, and a turn's end that a caller's next Send waits on, is never held behind the window (clarification 110; `channels.coalescing`). A control frame's wake goes to the front of the loop's ready queue, and on CPython's selector loop its reader's task resumes there too, so a callback request is never held behind the loop's queue either; every other wake keeps its order (clarification 132). The Syncer syncs the log: after reading the store's commit count, the host-appended files dirtied for it and the channel files a waiting barrier needs, one after another (clarification 129: an adaptive wave, a burst's round of four or more files at once, shortened those rounds but cost B2 about 20 ms at p99 over W1, so it is a scratch host's `CLAUDE_HOST_SYNC_WAVE` for the width and `CLAUDE_HOST_SYNC_WAVE_FROM` for the threshold, for measuring; `health.sync.wave.ways` counts each way's rounds by size), then the log once, at once for a waiting barrier or at least every 25 ms while commits are pending; then one wake of the loop. The read batches, the writer's evidence, `send`, `launch`, `collection.collect_session` and the control path (a control's issue and its reply's commits; `dispatch_control` and `begin_control` answer their caller only after the barrier: clarification 134) commit deferred and wait at the barrier before they write to a CLI, answer a caller or start a process (the collector's close keeps its journal inline); `launch` also makes its new directories and files, its own and the builder's (`build_launch`'s `write`), with no sync on the core's thread, and the round its barrier before the spawn waits for syncs them before the log; a barrier acting for a session (the writer's, `send`'s) also waits for that session's channel files to be synced through everything its readers had read, so whatever was decided from them is on disk first. A Send's or steer's reply is written to its caller by the barrier's release itself, the moment the sync holds, and its connection writes no second packet (clarification 125(b); `barrier.replied_in_release`). The writer's barrier for an answer decided in a read waits for that read's commit, which holds the request's event, its decision and its intent, and for the channel bytes read when it was decided, not for later commits or frames (clarifications 121 and 123). Every other commit is synced inline before it returns, named by site. Adopted channel files after a run that did not stop cleanly count as durable only once synced again (in the background), and a clean stop syncs every channel file read past its durable length.
- **The log restarts:** a checkpoint thread copies the log back on its own connection, PASSIVE only, 1,000 frames at a time; once the log holds 4,096 frames the core, right after a commit, copies the last few itself (one PASSIVE checkpoint of at most 256 frames that never waits on a lock: two syncs), so its next write restarts the log (SQLite syncs the header then). Both are counted in `core_syncs` by site. So that a device stall never becomes a long step on the core's thread (clarification 110), the core skips that tail while a log round's syncs are in flight and for 2 s after a tail or a log round took over 25 ms (`checkpoints.tail.skipped_by`); the log then grows until the device recovers, and past about 1 GiB only a sync in flight holds the tail, so it stays bounded (`log_bytes.largest`, `restarts`).
- **The record when it changes (R2.13):** a batch writes a session record only when it changed beyond `last_native_cursor`, `last_activity_at` and `last_subagent_cursor` between two non-null values; a held record is written once due (held 200 ms) by its session's own next batch, else by a flush step that ends at about 5 ms of writing (checked record by record as the batch writes them, its commit set aside: clarification 129), overdue records first, so within about 250 ms; also by its next real change or at a clean stop. A held write never holds the card's live fields: when the session's settled clock or collection check moved, the Catalog's touch writes `settled_at` and `collecting` into that batch's transaction (clarification 137(5)). After a group run that did not stop cleanly, and after a rolled-back read, `syncer.rederive` restores those keys from the committed events.
- **Crashes and failure:** a host crash, `kill -9` included, loses nothing. A hook or permission answer the CLI already had when the host died, before its `stdin_written` evidence committed, is sent once more at adoption as its stored decision, byte for byte (in either mode, as before R2); Claude Code drops it silently (2.1.330, checked on a real session, clarification 119), and a Send is never written twice. A machine crash under group mode is found at the next start (`meta.sync_run` names another boot): `meta.store_epoch` rises by one, the next event's seq jumps 1,000,000 past the newest and one incident says so; only commits after the last completed sync can be gone, none of them acknowledged, and an event may name a channel byte that never reached the disk, one nothing acknowledged depended on: its readers answer `short-read` (`raw_frames` skips it, `raw` raises its `OSError` with `ENODATA`, R1's rows record a `short-read` diagnostic for that event, adoption ends the session with `protocol_attention`). A sync error, or no completed cycle for 5 s with work waiting, falls back to inline for the rest of the run (incident `group_sync_fell_back`): waiting inputs withheld, waiting Sends answered an error, held records written, no session lost.
- **Acknowledged on every route only once synced** (clarifications 141, 143; Audit 3 F2, F3): a committed row is not acceptance. `receipt`, `session`'s `last_receipt`, a duplicate Send, `permission_receipt` and a pending `control_receipt` (`syncer.unsynced_acceptance`) are answered by the core after the barrier, and by the Reader (another process, which sees a commit before its sync) once the boundary the Syncer publishes covers its snapshot: `sync-boundary` in the state root, rewritten with no sync only after a sync completed, tied to this run's `meta.sync_run` (another run's is never trusted), marked inline by a fall back's last sync and a clean stop, removed by an inline start; the Reader waits holding no read transaction, with no deadline (`health.sync.boundary`). A Send's admission (its accepted receipt, the session's update, its input intent and the receipt with its `intent_cursor`) is one transaction under group sync, so no snapshot holds the receipt without its intent and the raw bytes the intent names (clarification 144), and its live state shares that boundary: a rollback puts the record and pending set back exactly, and its input is queued for the writer only once the transaction has committed. The raw files a covering sync takes (a log round, an inline sync, the settle) are owned until synced or given back, still under `raw_lock` (`Syncer._owned`), and after a fall back a barrier passes only once they are synced and then the log: by the settle (its failure is the error of the barriers waiting on it) or, after a failed settle, by the barrier's own inline sync, which reports its own error while storage still fails (Audit 3 checks 2 and 3). A receipt already written answers at once. The writer checks its storage guard again at the actual stdin write (the release's and a met-at-call one), so a failure while an input waited withholds it as one found before the wait (`barrier.withheld_in_release`).
- **Proofs:** `scripts/test_claude_syncer_group.py` (the same store either mode, the acknowledgement fence on every route and the writer's guard at the write, the rule that bites, the held Syncer, the launch's barrier, the fall back, a control frame's wake and its task at the front of the loop's queue, a Send's one reply by the release, the log's restart and the tail held on a slow device, no sync on the read path and the barrier's channel sync, the collector's deferred commits, the control path's deferred commits and its caller's answer after the barrier, a launch's files synced by its pre-spawn round, the record filter, its flush budget and the card's live fields through a held write, and its re-derivation) and `scripts/test_claude_syncer_crash.py` (`kill -9` under that delivery rule, `callback_rule`, and an imitated machine crash on ten stand-ins, every Send acknowledged by its reply or a receipt read kept, that names the events past each cut channel file and every reader's answer; the rows rebuild's `short-read`).

## Seats through the oc_* scripts

**Antigravity Managers and workers share this host, not Claude's native identity.** Ordinary `seat quick --agent
quick-neon-xhigh`, `wait`, `info`, `socket` and `wait --socket` use the additive
`call("antigravity", operation=OP, **params)` ABI. `launch` takes the preallocated `host_uuid`, explicit model/effort,
complete composed `system_prompt`, `doctrine_source`, agent/program/socket/parent and labels; optional numeric
`context_target` is advisory. The stored read ABI is listed below. `send` takes `execution_id`, generation, `message_uuid`, exact original/submitted
text, optional stamp, and optional `only_if_idle: false` (under the same command lock, after duplicate lookup and before any write, raising typed `SendBusy` with `not_ready`/`own_turn`/`pending_input`/`wake_due`/`retry`; health `antigravity_send_only_if_idle: 1`) plus optional per-input `result_boundary`. `state`, `list`, `receipt`, `context` and read-only `turn_reply` (committed `PLANNER_RESPONSE` rows, never `~/.gemini`) read that same record; bounded `close` (idle-guarded by default, also refusing `wake_due` background work and `schedule` once the execution has called the native `schedule` tool, whose timer or cron starts turns by itself after `fullyIdle`; or operator-`authority` forced) wraps `Native.close` without rewriting it; receipts are turn-bounded and immutable once consumed/completed, delivery is scoped per turn, and `oc_agy.collection` reads per-input boundaries through `oc_agy.read_result_attribution` (structured `execution_id`/`message_uuid` Result header fields first, or the legacy `Result execution:` header line) while refusing `result_required: false` explicitly ([ap:17JJDA], [ap:S55VM8]). Health advertises
`antigravity_interface: 1`; the adapter never starts or restarts the service. `agy-UUID` is the host execution id,
not `native_session_id`, `cc-UUID` or `opencode_session_id`.

**Neon Manager host interface.** Native `launch` accepts `role: "Manager"` as well as the
unchanged default `worker`. The Manager keeps the same private workspace, generation, native
owner and immutable launch facts; its `result_required` label is false and its typed
`labels.manager_session` is retained. Explicit worker requests keep their old launch hash.
Health advertises `antigravity_manager: 1` and `antigravity_events: 1`. New Send receipts
include `durable: true` through the existing durable admission; that is not native consumption
or a completed answer. Receipt lookup remains by exact execution and message UUID, including
an original-generation receipt after native resume changes the current generation.

Read-only native `events(execution_id, offset=0, limit=100)` returns schema version 1,
Store identity, execution and host UUID, current generation, stable projection epoch, total,
next offset, `has_more` and ordered `rows`. Each row has a stable UUID and sequence, source
generation, native conversation and step, native type/source/status, timestamp, model and
exact text with byte size. Explicit user input and model planner prose are distinct from
metadata. Tool observations and system data remain metadata, with empty calls; they are not
Refine prose or invented inspection evidence. The App adds its existing opaque refs, item
keys and row semantic facts; the host does not mint App authority.

Rows use the first committed native prefix representation. Reobserved history after resume
keeps the same body, identity and position; separate identical-text steps stay separate.
Mutable call or receipt records never enrich old rows. Append changes total and paging
progress, not the epoch; a semantic projection change requires a new version and epoch.
Reads never observe native files, reconcile, resume or send. `events` reads the kept
`agy_event_order` range rather than sorting the execution's history per page. A rebuild keeps
the current epoch readable until its replacement flips; a caller whose epoch changes restarts
its walk. Until the first order is published, `events` and `turn_reply` answer retryable
`order_pending`. Stored events and turn replies remain readable while the host is stopping.

Manager self-forks use the existing native binding and fork admission and still create
workers, never another primary Manager. The native `run_command` hook adapts its command and
folder to the shared root-search and delete checkers, retaining their existing policy.
For a Manager `--fork-self` invocation, that same PreToolUse hook retains immutable
`original_args` and separate `rewritten_args`, carrying `AGY_CONTEXT_TOOL_CALL_ID` and
`AGY_CONTEXT_TOOL_CALL_BINDING` only into the actual shell invocation. The bound native
`fork_call` read takes the existing execution, integer generation and private generation
binding plus those call fields. It returns exact original and rewritten arguments and
native call identity only while that generation's Manager call is positively in progress,
before its final PostToolUse or completed ACP update. Initial native non-daemon background
return is not that completion. There is no latest-hook search, age rule, wrapper file or
process registry. `oc_seat` uses the existing original-command matcher and per-Manager
one-call claim, then the existing native fork and exact first-input receipt.
Manager composition and advisory context are described in
[the Manager guide](claude-headless-manager.md#native-neon-manager-composition).
These host changes require the documented warm activation; file installation alone does not
prove that the running host or App has loaded them.

The native composer is `claude_headless.antigravity.compose_quick_worker_prompt`, with the whole quick doctrine
and source/hash manifests. Scalar JSON labels `prompt_manifest` and `native_context_reference` retain that
provenance and the alias's 498,303-token planning reference (separate from the reported native window).
The CLI records its first message and UUID before launch, reconciles that exact receipt after a lost reply and
never repeats a possible Send. Before first input, the host checks the fresh native owner's private
`--log-file` and its `.PID` worker log, bound by the front PID and native session id. A native
`Failed to preload the session's MCP servers: context deadline exceeded` warning is written before
`session/new` replies. That exact failure closes through `Native.close` (sending `session/close`,
closing stdin, and on `channels` terminating the witnessed `O_RDWR` FIFO frontend so exit drains
commit `owner='gone'` and `owner_evidence`) and reports `start_failure.code: mcp_preload_failed`
with a never-written first input, setting `closed: true` only when process absence and an unheld
`owner.lock` are checked. The quick starter polls `closing failed start` only while owned with no
`protocol_unknown_reason`, retains that failed input record and retries once with a fresh
execution and message UUID; an interrupted close surfaces a non-retried `SeatError` and a second
failure surfaces the same typed reason. A lost reply, possible input write or unverified close never
takes this retry. There is no added sleep or turn deadline.

This is a negative failure check, **not positive tool-catalog certification**: the native build
exposes no catalog receipt over ACP. Missing or changed diagnostic formats remain visibly
unavailable in `mcp_preload`, and normal successful setup retains that qualification.
`ready` means setup and applied choices verified, not work done. The host's `phase`
owns native work/task/wake state; job collection also requires its socket Result and no required incomplete
delivery. Ordinary wait emits the concise outcome line and `--tail` Result excerpt (pointing to
`seat info agy-UUID --diagnostics` on attention or failure, with deduplicated reasons once). `seat info agy-UUID`
prints concise status by default (`--tail N` reads the committed `turn_reply`); full diagnostics and proof arrays
stay in the existing host records and explicit `seat info agy-UUID --diagnostics` inspection (potentially large;
redirect to a file). Result tails and numeric wait outcomes are unchanged.
Operator output retains delivery and context qualifications. Native `fork`, `resume` and `load` (`antigravity_native_fork`/`_resume`/`_load`, `agy_lifecycle.py`, contract [ap:YZLENT] §3.5.5) use ACP `session/fork`, `session/resume` and `session/load` with distinct child ownership, new generation bindings, verified choice readback and honest uncertain delivery (`oc_seat` `fork --base`/`--self`, `wait --fork`, `forks`, `resume`).

A gone native owner never reports its historical own turn as running: positive settled completion
still gives `done`, otherwise `attention` explains the unsettled exit. `own_turn` remains history.
Socket occupancy is the stored-fact projection `oc_agy.socket_occupied(record)`, not another phase
oracle. Gone releases only with matching host `owner_evidence`: the recorded process witness was
checked absent and the existing run-directory owner lock was checked unheld. A missing witness,
run directory or lock supplies no absence proof; unknown ownership remains occupied. These checks
belong to native exit and reconstruction, never to a feed or CLI read.

**Stored Antigravity reads** (`health.antigravity_feed: 1`; [ap:NQ6Z23] §5.3–§5.8).
The same `antigravity` method serves these operations through `agy_reads.answer`, on the Reader
when its switch is on and attached, or on the core through the same function otherwise.
Every read is stored-only: no observation, reconciliation, write, card computation or report
computation. The operation list is `health.antigravity_operations`; `health.reader`
reports Reader readiness and handoffs. The combined host does not yet expose the
specified `health.antigravity.reads_on` field.

| Operation | Parameters | Answer |
| --- | --- | --- |
| `state` | Exact `execution_id` | Stored execution without `system_prompt`, its card's delivery/context/work/usage facts and the last input's receipt boundary; `None` for an unknown execution. |
| `card` | Exact `execution_id` | `{card, version, card_version, updated_at, store}`, or `None` for an unknown execution; an absent publication has `card: null, card_pending: true`. |
| `resolve` | `prefix`: 8–32 lowercase hex digits, dashes ignored | `{execution_id: "agy-<uuid>"}` from an indexed UUID range, at most two rows; ambiguous or absent prefixes have the codes below. |
| `list` | `socket` or `execution_ids` (at most 200); optional `after`, `limit` (at most 200) | `{rows, has_more, next_after, version}` of stored states in host UUID order; no unfiltered form. |
| `select` | `by: role \| program \| socket \| parent \| execution_id`, text `value`; optional `after`, `limit` (default 200, at most 200) | `{store, rows: [AgyCard], has_more, next_after, version}` in host UUID order. |
| `changes` | `since=0`, `limit=200` (at most 200), optional `ids` (at most 200), `hold_ms` (at most 30000) | `{store, version, has_more, rows: [AgyCard]}` in `(version, host_uuid)` order. |
| `inputs` | Exact `execution_id`, optional receipt UUIDs `seen`, `newest`, page continuation `after`, and `limit` (default 200, at most 200) | `{complete, inputs, has_more, next_after, version}`; `complete` describes the requested interval, not whether this is its last page. |
| `events` | Exact `execution_id`, `offset=0`, `limit` (at most 200) | Ordered conversation `rows`, `total`, `epoch`, `next_offset`, `has_more` and identity fields described above. |
| `turn_reply` | Exact `execution_id`, optional `message_uuid` (otherwise the last input) | That receipt's committed reply, read over its turn's kept-order range. |
| `receipt` | Exact `execution_id` and `message_uuid` | One stored receipt, behind the durability fence. |
| `export_original` | Exact `execution_id`, `part: records \| events`, optional `after`, `limit` (default 200, at most 200) | `{execution_id, part, rows, has_more, next_after, cut}`, with the full execution `record` on the first records page. Stored rows only, no files or derived tables. |
| Unbound `context` | Exact execution/generation, without a private generation `binding` | The published card's context report; bound context is still a native boundary. |

`changes`, `select`, `list`, `events` and `export_original` apply the 1 MiB page
rule with at least one row: an indivisible large row travels whole.
Follow `after=next_after` while `has_more`; for `events`, use `next_offset`; for `changes`, use
the returned `version` as `since`. A single-record read or mutation reply is never byte-capped.
The complete-through `changes.version` is the last row's version while `has_more`, otherwise the
store head in that read transaction. A changed `store` identity requires a full resync.
Held `changes` use the Reader's existing `data_version` watcher, occupy no worker or read
transaction, query immediately on registration, and query once more at the hold deadline.

`export_original` records are ordered by `(kind, record_key)`, events by `seq`;
`next_after` is respectively `[kind, record_key]` or the last sequence. Each row's
`body` is the stored JSON decoded as a value. Read records, then events, accepting
the pages as one original only if every `cut: {records_version, events_through}`
is equal; otherwise restart from the first page. An unknown execution answers
`None`, and an execution with no events has `events_through: 0` and one empty
events page. Native conversation files remain the consumer's responsibility.

The stored `delivery(execution_id, after?, limit ≤ 100)` read is implemented by
`agy_reads.delivery_page` through `agy_reads.answer`, listed in `agy_reads.OPERATIONS`
and advertised by `Runtime.health`. It answers `{results, has_more, next_after, version}`,
with stored `{result_id, required, state, proof}` rows in result ID order, at most 100 rows
and 1 MiB with at least one whole row; an unknown execution answers `None`. It never
observes or computes a report. C1 uses it when advertised.

| Code | Meaning |
| --- | --- |
| `unfiltered_list` | Neither `execution_ids` nor `socket`; the host refuses before reading rows. |
| `limit_too_large` | A row limit above 200 or more than 200 execution IDs. |
| `order_pending` | `events` or `turn_reply` has no published order yet; retryable, `retry_after_ms: 1000`. |
| `prefix_ambiguous` | Two UUIDs match `resolve`. |
| `prefix_not_found` | No UUID matches `resolve`. |

These use the existing coded-error envelope. `oc_agy.resolve_id` returns an exact `agy-` ID
locally and makes one `resolve` request for a prefix, never a `list` or `changes` scan.
`oc_agy.records` forwards `list`; the host's `unfiltered_list` becomes a `SeatError`, with
no duplicate client refusal. Reply lines carry exact `agy-` IDs; display labels may stay short.
`seat_turn.read_state` recognizes the host's `prefix_ambiguous` as its existing
ambiguous-handle error and `prefix_not_found` as gone, without changing the
resolver's host error object.

`agy_put` advances the backend-only version only when a record's JSON body changes, including
plain execution saves that have no event. A changed write marks the card for publication;
publication takes a new version so feed readers see it. `agy_meta` and `agy_versions` remain
separate from Claude's Catalog, cards and sessions.
Selection compares the stored program AP handle and parent launch string verbatim (Claude and
OpenCode parents work); only socket uses Catalog `socket_core` normalization. Selection has no age window.

An AgyCard carries `id`, `execution_id`, `host_uuid`, `backend`, `native_session_id`, `generation`, `role`, `agent`,
`model`, `effort`, `program`, `socket`, `parent`, `labels`, `created`, `recency`, `last_input_uuid`,
`last_input_at`, `owner`, `durability`, `state`, `phase`, `occupied`, `busy`, `ready`, `archived`,
`own_turn`, `fully_idle`, `wake_pending`, `tasks: {coverage, count}`, `pending_inputs`,
`delivery: {complete, required_incomplete, observation_pending, incomplete_count, hook_coverage_known, source}`,
`terminal_error` and `reasons`, plus `delivery_report` and the published `context` report.
Freshness is explicit: `version` and `agy_version` are the row's native change version;
`card_version` equal to `version` means current. A stale or missing card makes phase-bearing
reads answer `phase: unknown`, reasons `card_stale` or `card_pending`, and `delivery.complete: null`,
never a stale `done`. `updated_at`, `created` and `recency` use epoch seconds.
`busy` means phase starting or running; attention can be not busy yet still occupied.
Phase keeps its six native values; a missing id is an empty selection, never a new native phase.

`agy_reads.card_body` is the one card function. The publisher computes delivery and context from stored
records in its worker thread, then writes by version compare-and-set. Reads only load that card.
The report keeps scalars and ID lists capped at 200, with full lengths in `<name>_count`;
proofs remain in stored result records, available through the stored `delivery` page.
Published cards also carry P2's additive `card1` body. Context carries the publication's clock and age, not a read-time
refresh. Observation belongs to native boundaries and the owner-side observer worker, never `state`
or unbound `context`. Input rows are ordered by the receipt index `(accepted_at, message_uuid)`,
strictly after `seen` through `newest` inclusive (omitted boundaries mean the beginning/end).
Each row is `{id, generation, accepted_at, status, consumed, completed, stamp, read}`, with `read`
projecting native consumption. Missing or reversed boundaries, or an absent execution, return
`complete: false` and no inputs; no input text is exposed.

Terminal errors are `{category, message}` or null. Categories are `provider`, `protocol`, `runtime`,
`delivery`, `interrupted` and `unknown`; legacy strings still read as runtime errors, never inferred
interruptions. Explicit native cancellation can report interrupted. C1's temporary adapters accept the
pre-activation array-shaped `list` and whole feed answers; R7 removes those old-host branches after activation.

### Host lifecycle, close, holds, and Neon account switch (P2 rev 2.6, [ap:DSXMTG])

One host collector (`claude_headless.collector.Collector`), driven from `Host.lifecycle_tick`,
judges resident Claude and Neon sessions from `card/1` (`scripts/session_card.py` and
`claude_headless.card_writer`) on card change or deadline (at most 16 judgements/tick and 4 closes
in flight across both runtimes; class graces: 15 min for `job`/`base`, 3 h for `conductor`/
`manager`/`standing`/`unknown`, counted no earlier than `meta["lifecycle.collector_epoch"]`).
Beside the stored read operations above, the `antigravity` method serves these lifecycle and
account-switch operations (advertised in `health.antigravity_operations`):

| Operation | Parameters | Answer |
| --- | --- | --- |
| `close` | `execution_id`, optional `generation`, `only_if_idle: true`, `force: false`, `decider`, `binding`, `timeout: 30.0` (rejects removed `authority` with `ValueError("authority is replaced by decider")` and rejects `item`) | `{execution_id, generation, closed, timed_out, close, card}`. Admits under `command_lock` via `may_close`, commits `state: "closing"` + `close.decider` through `durable()`, then runs host-owned `close_task.run` (`rpc` 30 s → SIGTERM 10 s → SIGKILL 10 s → `close_stuck`, census by binding + release checklist). Caller `timeout` bounds only the wait (`timed_out: true, closed: false`); the close is never cancelled and the generation is never reopened. `force: true` requires a decider kind other than `unknown`/`collector`/`keeper` and also admits `owner: "unknown"` with an alive witnessed frontend (terminate by witness); absent frontends end by census + re-read, never force. |
| `hold` | `execution_id`, `class` (`tenure` \| `base` \| `stays`), `ref`, optional `expiry`, `decider` | `{hold, card}`. Same session-scoped collector-only hold contract as top-level `hold` (`forgotten` refused; survives resume; clears settled clock). |
| `release` | `execution_id`, `ref`, `decider` | `{released, hold?, card}`. Records `released: {at, decider}` and restarts the settled clock. |
| `drain` | `runtime: "neon"`, `decider` (not `unknown`/`collector`/`keeper`), optional `binding`, `timeout: 30.0` | `{gate, closed, not_settled}`. Closes the Neon start gate (`reason: "drain"`), saves the outgoing account's quota reading, and idle-closes every settled Neon session paced at 4 in flight. |
| `neon_gate` | `action: "status" \| "close" \| "open"`, `decider` (for `close`/`open`; not `unknown`/`collector`/`keeper`), `account: "neon:<label>"` (for `open`), optional `binding` | `{gate, login_account}` (`gate` stored durably in `meta["lifecycle.neon_gate"]`, surviving warm restart and crash; `status` is allowed while stopping). First H2 start initializes the gate closed (`reason: "activation"`). On a switch or `login_changed`, `open` checks in order: machine `neon_quiet == "yes"` (else `not_quiet`), `login_account` matches the enrolled label's SHA-256 identity (else `account_not_expected`), and a fresh `quota_read` succeeds with the `Gemini Models` 5-hour and weekly `remaining_fraction` and `reset_time` (else `validation_required` or `quota_unread`). An unchanged-account reopen after an operator/drain close checks only `login_account`. |
| `quota_read` | none (internal one-use epoch-bound `token` used only by a pending `neon_gate open`) | Projected `agy --log-file <private> usage --json` payload run under `Runtime.spawn_lock` (the one authority for every harness-started `agy` process), or `neon_gate_closed` / `validation_required`. |

**Codes, deciders, and items (P2 §4.11, §5.2–§5.3).** `SendBusy` adds `closing` ("the native
frontend is closing; the next input resumes a new generation"), and operator close refusals raise
`SendBusy` with `may_close`'s code (`own_turn`, `pending_input`, `wake_due`, `retry`,
`work_unknown`, `schedule`, `schedule_unknown`, `not_ready`, `owner_uncertain`, `closing`, `gone`).
Every close and forget records a typed `decider` (`DECIDER_KINDS`: `collector`, `keeper`,
`watch_seat`, `manager`, `dan`, `history`, `session`, `unknown`); a verified live session `binding`
attests `manager` or `session`. No host verb writes an item's disposition (`dispose_item` and any
`item` parameter do not exist; card items end only via `cause_gone`, while watch-seat dispositions
live in the engine's queue). Additive stored fields (`card1` on Catalog cards and `agy_cards.body`,
`CARD_FORMAT` 3, plus existing `meta` keys `lifecycle.collector_epoch`,
`lifecycle.envelope_unreviewed_raised` and `lifecycle.neon_gate`) are ignored by older hosts.

**Neon account switch and hard cross-account refusals (P2 §4.8.2).** Every Neon generation launch,
fork, resume and load passes through `Runtime.admit_generation` under `launch_lock` and again inside
`Native.setup`'s `Runtime.spawn_lock` (re-read at ready; a refusal at spawn/ready closes the
generation `no_process` with `setup_refused:<code>`). `antigravity.login_account()` reads
`~/.gemini/antigravity-cli/antigravity-oauth-token` as JSON, maps `id_token_email` through the
subscription registry (`oc.sh subscriptions enroll neon:<label> --identity <email>`) to a 16-hex
SHA-256 `identity` + `neon:<label>`, never reads or stores the `token` object or raw address, and
fails closed as `neon:unknown`. Comparisons always use `identity` (never the label alone). Every
resume, load, fork and live `Native.send` compares the generation's stamped `account.identity` with
the active login (exact duplicate `Send` receipts still return without rewriting); mismatches or
unreadable/unstamped accounts raise coded host errors (`neon_gate_closed`, `login_changed` which
also latches the gate closed, `account_unknown`, `account_mismatch`) and write nothing for the
session — callers start a fresh seat once the gate is open (`may_send` rule 3 also answers
`account_unknown` for an unstamped absent Neon card).

The switch CLI is `bash scripts/oc.sh neon_switch`:
- `drain` — closes the start gate, saves outgoing quota, and closes settled Neon sessions;
- `quiet [--json]` — asks `health(neon_quiet=true)` (falling back locally to `census.agy_processes()`
  if the host does not answer within 10 s); exits 0 **only** on `yes` (complete `/proc` scan: zero
  exact `comm == "agy"` processes across all users, zero host-user descriptors on the login file,
  and unchanged login file stat across the scan; `not_inspected` counts non-host-user tables);
- `gate status | close | open --account neon:<label>` — manages the durable start gate (`drain` and
  `gate` answer `not_advertised` on older hosts); on 403 `VALIDATION_REQUIRED`, keeps `validation_url`
  (extracted by `google.rpc.ErrorInfo` key) in local state only (never Workflowy or Git) and prints
  the second-verification operator step alongside `oc.sh usage`;
- `check` — upgrade check verifying login JSON structure, enrollment, and that the installed Neon
  binary program name is still `agy`.

Activation bootstrap (P2 §8): H2's first start creates the gate closed (`activation`), followed by
`drain`, `quiet` until `yes`, and `gate open --account neon:<label>`. Full switch procedure and
allocator quiesce order: [ap:FYI735] and [ap:DSXMTG] §4.8.2 / §8.

Fresh Antigravity frontends now use the existing FIFO/file channels. A host warm restart reattaches the
**same live ACP process**, native conversation, generation, private context binding and applied choices;
it does not call native resume/load/fork, set choices again or send another prompt. The inherited owner
lock and exact PID/start/boot plus recorded channel identities must agree. At spawn, `channel_identity`
records each actual channel's device, inode, file mode and open status flags. Real agy duplicates ACP
outputs before redirecting fd 1 and fd 2 to its frontend log. Attachment therefore requires exactly one
current descriptor per recorded channel, not fixed alias numbers or matching stored ids alone.
Missing, ambiguous, replaced or differently opened channels install no writer. Descriptor-local
close-on-exec is not an open status flag and can differ after duplication. Older records without this
additive field keep the strict fd 0/1/2 rule; their redirected outputs cannot be retroactively certified.
Claude's protocol 1 rule is unchanged. Complete ACP frames and their
projected state commit with `acp_offsets`; a partial UTF-8/frame suffix remains unread until complete.
The successor restores hook transcript references, Workflowy invocation associations and the existing
per-call delivery records. Accepted ranges and historical consuming invocations remain evidence, not
new input or permission to inject again. A late response reconciles its original input receipt.

The `session/new` response binds native conversation identity in frame order, before the RPC waiter
resumes, so a same-chunk update cannot be mistaken for a foreign conversation. An update alone does
not establish identity; once known, a different conversation still latches unknown. At reconstruction,
only the exact old mismatch reason can be retracted: the complete retained stdout snapshot must name
no foreign conversation, with no missing committed prefix or known retention loss. Missing, partial or
unreadable evidence leaves the reason unchanged. Retraction journals the snapshot hash and frame counts;
it replays no frame or input and changes no ownership, delivery or completion fact.

Hooks and bound context calls wait before connecting across the host gap; a possibly written request
is never retried. Missing replies, unwritten input and partial or uncertain insertion retain their actual
qualification without replay. `health.antigravity_warm` reports this start's adopted, ended, legacy pipe
and uncertain identities; `health.warm` also includes them for the existing restart outcome. Unknown
channel protocols or witness/file disagreement leave the owner
untouched and unknown. Existing pipe generations cannot be converted in place: they retain their pipe
qualification, and a host departure can interrupt them. Source installation alone is not live survival
proof; the bounded warm extension's record is [ap:RFGYOT], with its identity repair at [ap:T6QI4W].

Native transcript continuity belongs to `claude_headless.agy_context.Transcript`. Ordinary `RUNNING`
rows and partial tails stay outside its pinned prefix. A background command can leave a permanent
`GENERIC / RUNNING` async start. Its exact native background-task marker must name the same
conversation and start step. The owner admits those original bytes once later contiguous complete
progress can join the pinned prefix, or a complete native `SYSTEM_MESSAGE` matches that task as
finished or canceled. Later steps without the marker, or the start alone, are not that evidence.
Every admitted byte still participates in strict prefix SHA-256 continuity. This frontier correction does not settle native
turns, input receipts, tasks or wakes; the existing phase and required-delivery checks still do that.
At native fork, `snapshot_fork_provenance` also checks the exact completed consuming
invocation inside that prefix. A later pending frontier can qualify current
residency without turning that proved parent delivery into an inherited unknown.
The snapshot retains prefix, pending and lost-continuity facts separately;
unknown, incomplete, compacted and in-flight required results are not promoted,
and fresh child delivery remains independently required.

Plan and decisions: [ap:0OP1FK]. A seat is one host conversation with role `conductor`, `worker`,
`helper` or `base`, started by a script through `claude_headless.client`; nothing Claude-specific
lives in `oc_client.py`. Two modules:

**Launch and send stamps** (`scripts/oc_stamp.py`; contract [ap:CLOD2S]). Every launcher writes the
launch stamp (`stamp_v`, `row`, `row_by`, `leg`, `socket`, `launcher`, `program`) into the launch
`labels` (only the known keys) and into an OpenCode session's `metadata` (every key, so a fork
overwrites its base's); `--row` overrides the row. Every script sender and the host's own senders
(recovery, restart and watch notices) put a send stamp `{v, kind, sender, sender_kind, leg?,
socket?, row?}` on the message: OpenCode in the prompt's `metadata.stamp`, Claude as
`receipt["stamp"]` (`send`/`steer` take an optional `stamp`, checked by `validate_stamp`; a bad
one is kept as `{"invalid": …}`, never a refusal). Scripts send it only to a host whose health has
`send_stamp`, since an older host refuses an unknown parameter. **Activation:** launch stamps,
`--row` and OpenCode send stamps work from disk at once; Claude send stamps need the warm host
restart (`oc.sh claude_restart --warm`).

* `scripts/oc_backend.py`: **routing** `backend_for(agent | model ref)`: `anthropic/*` → Claude
  Code on Max, everything else (also `openrouter/anthropic/*`) → OpenCode; one loud global switch,
  `.oc_config.json` `"claude_backend": "opencode"` or env `OC_CLAUDE_BACKEND=opencode` (env wins); an
  agent file with front-matter `backend: claude-code` refuses that switch. `claude_launch_choice`
  maps an agent/`--model`/`--variant` to host model + effort (Opus and Fable alike).
  **Ids** `resolve_claude_id`: exact `cc-UUID`, a bare UUID, or `cc-` + a unique ≥8-hex prefix;
  never OpenCode's `resolve_sid`. **Host** `connect()`: `OC_CLAUDE_HOST_SOCKET` overrides the
  default socket; an absent host or one without `seat_interface` refuses (exit 8); it never starts
  a host. **Quota guard** `quota_guard` before every new seat or Conductor: the freshest native
  rate-limit frame across records must show seven-day < 0.97 (a window past
  its reset counts as reset), else exit 6; at most 5 busy seats (worker/helper/base), else exit 7.
  Only a known exhausted status counts as exhausted (an unrecognised one warns). A follow-up to an
  existing seat is never refused for quota, only warned; overage in use refuses both.
  Thresholds: `claude_quota_seven_day`, `claude_max_seats` in
  `.oc_config.json`, or `OC_CLAUDE_QUOTA_SEVEN_DAY`, `OC_CLAUDE_MAX_SEATS`.
* `scripts/oc_claude.py` (`oc.sh claude …`): `start` (guard under a cross-process lock → `launch`
  with labels → print `cc-…` → wait `ready` with settings read back and Workflowy tools restored → `send` → Claude's exact echo),
  `status`, `wait`, `info`, `follow-up` (idle only; context check first; a still-scheduled recovery is
  superseded, one already claimed waits; host `resume` of the same UUID when the process ended),
  `socket`, `cancel` (release the inputs its ended process can never answer, cancel a still-scheduled
  or blocked recovery, then `close_input`; a busy seat is refused), `resolve` (one selector: an
  escalation `--incident`/`--all-escalations`, a recovery with the inputs it covered `--recovery`,
  the unanswerable inputs `--release-input`, a durability failure `--clear-infrastructure`), `quota`,
  `route`. On a host with `release_input`, `follow-up` and `cancel` release a pending input no
  process can answer themselves (never replayed; a line says so), as the pane's reconnect does for a
  Manager, and `follow-up` closes a process blocked at launch before resuming it: an overnight crash
  whose recovery failed on an expired login takes a follow-up, a cancel or a resolve once the login is
  fixed, with no forced replacement.

**`oc_seat` and `oc_quick` on top (callers unchanged).** `oc_seat quick --agent quick-opus55-‹level›`
or `quick-fable51-‹level›` / `quick-fable52-‹level›` (medium · high · xhigh · max),
or any quick agent with `--model anthropic/…`, starts a Claude quick
worker or helper: role `worker`/`helper`, cwd the quick-worker folder, labels mirroring OpenCode's
metadata (`title`, `kind`, `quick`, `manager_session`, `parent_seat`, `conductor_id`/`_n`,
`variant`), and it prints `⚡ QUICK WORKER cc-…` the moment the host registers it. A helper's agent
uses the four DeepSeek pools by room left, chosen at start: `quick-ds41go-flash` (DeepSeek on OpenCode Go),
`quick-ds41ollama-flash` (Ollama Cloud Max), `quick-ds41cmdcode-flash` (Command Code GOAT),
`quick-ds41opendesign-flash` (Open Design Go Max), coldest open posture band first with ladder order
breaking ties. Closed or wall pools are skipped while another has room. `quick-ds41-flash` on
OpenRouter and CAST's remaining steps [ap:DDXU5A] stay outage and refusal fallbacks, including a
later provider error, on the same socket. An agent name alone no longer pins a pool: fixed-pool starts,
including live proofs and tests, pass `--model`, or a program's allocator line closes the other DeepSeek
families. `quick-haiku55-high` is only for
a company-facing program Dan identifies — restricted programs carrying `rule:no_chinese`, because no
Chinese model may run there — unless Dan names a different helper. On both backends,
program worker/lead starts (quick, dispatch and forks) keep the existing ownership prefix, then
`[ap:SOCKET] · ROLE · existing detail`. The worker's **own** top-level `dispatch.role` supplies the
marker (underscores become spaces), never a nested `prompt_for` role; a no-dispatch quick prompt
puts `session_role: ROLE` beside its opening SkyView line. This is display metadata, not a dispatch
or write grant. A SPEC_AUTHOR's strictness-pass socket says `STRICTNESS`; a Toolkit `Chain N`
ancestor adds `REMEDIATION` (also implied by FOCUSED_AUDITOR), including for split findings and
adjudication. Role alone cannot distinguish a first implementer from a remediation implementer.
No parallel role roster is stored in the scripts. Legacy named role/Prompt/stage-0 socket shapes
are fallbacks; no usable role says `QUICK` for a quick worker (normal: a quick job need declare no role) or `WORKER` with a warning for a dispatched one, never a guessed role.
Automatic detail is the existing socket-name hint (twelve words, 120 characters for the task
phrase); `--title` supplies verbatim detail but cannot remove the socket/role, even when empty.
Two read-only calls at start share one Workflowy connection: a guarded 80-line socket read
(long notes: head/tail; role headers belong at the top) and cached ancestry, never a subtree render.
Unavailable evidence warns and never refuses a launch; ancestry failure leaves remediation context
unknown. Helpers and non-program starts retain the old name-only/explicit-title policy unchanged.
Existing sessions are not renamed; no host or pane restart is needed. `--parent-seat`
takes `ses_…` or `cc-…` on either backend (a helper never starts helpers). `wait`, `info`, `socket`,
`resume` (`--model anthropic/M`/`--variant V` switch the same conversation first, verified by readback;
`--window`/`--land-by` refuse: the target is the host's), `cancel` and `resolve` take `cc-` ids; the one-session-per-socket guard and `socket` list
both backends (a Claude host that does not answer is said loudly and never blocks an OpenCode start).
`oc_quick --worker quick-opus55-‹level›` (or `quick-fable51-‹level›` / `quick-fable52-‹level›`) admits the worker against the host and the quota guard
before any write, and an `anthropic/*` Conductor `--model` likewise (level, composed prompt, host,
quota). `create` and `quick --fork-from` stay OpenCode: a `cc-` fork-from source refuses, and so does an
`anthropic/*` agent or model for `create` and for a `fork --base sb-…` (parked and forked in OpenCode it would bill
the API). A Claude Manager's own fork is `quick --fork-self` (below), which names no id: `--fork-from` stays OpenCode-only.

**Quick-program Project Maps.** `oc.sh quick --map "[ap:A]" --map "[ap:B]"` also accepts
`--map "[ap:A]" "[ap:B]"` or `--map "[ap:A],[ap:B]"` (forms may be mixed). Every handle resolves
before writes; duplicate nodes collapse in first-seen order. `policy.maps` records the full list;
`policy.map` keeps the first map, or null. Readers fall back to an old scalar `policy.map` when
`maps` is absent. Every fresh worker's first message names its maps and tells it to render each in full before
acting, on both backends; the scouted Conductor also renders each map, and OpenCode fork workers cross-check each.
`oc.sh seat quick --map …` accepts the same forms without `--fork-from`; with `--program` it defaults to the program's
maps. Without supplied/program maps, a top-level fresh seat infers them from the repositories named in its socket.
A fresh seat whose socket names a standing pack (a path ending `standing-pack.md`) gets no default map, with one line
saying so; `--map` or `--map-levels N` still give one. `--map-levels N` (1–4) assigns the seat's maps reading levels
1 to N in its first message (1: render each once, its standing rules bind, nothing deeper unless the prompt asks);
`--no-map` and the fork routes refuse it.
`oc.sh quick` infers on every route when `--map` is omitted, before writes, and records the result in the policy
(`--dry-run` shows it). Inference reads `system.config.get` → `project_maps_location`, then searches each direct map
under that location for the exact repository root path, in WSL or Windows form; paths to files/subdirectories and
similarly named repositories do not count as a map naming that root. Each inference prints one outcome line;
missing/unreadable settings, maps or a disconnected tab never prevent a start. `--no-map` (exclusive with `--map`)
skips defaults/inference and records `maps: []`, `map: null` in a quick program. Helpers get only explicit `--map`.

**Native Claude forks (`oc_seat fork --base cc-…`).** `fork --base cc-… --socket "[ap:S]" [--variant V]
[--model anthropic/M] [--target F] [--parent-seat …] [--no-wait]` (`fork_claude`) forks a Claude seat through
the host's `launch` `fork_from`: an ordinary new record (`wait`, `info`, `steer`, `resume`, the quota guard and
the seat cap apply unchanged) holding the base's whole conversation, in the base's role and cwd, from its stored
prompt and configuration, with the base's model and level unless `--variant` (on the launch line; the cache is
kept) or `--model` (warned: the cache is per model, so the first call writes the base again). Its one message
names its own id, its job socket and that the base's socket is not its to write; the base's own socket refuses,
and so does a Conductor or Manager base (a Manager's only fork is its own `oc_seat quick --fork-self`,
below, which takes the same `--model`; a Conductor's is its own `oc_seat fork --self`, below). Labels `kind: fork`, `seat_base: cc-…`. `dispatch --lead --pre-pass`
labels a Claude lead seat `pre_pass: true` (an OpenCode agent refuses); `resume` refuses a pre-pass unless
`--extend`. Author jobs fork the completed pre-pass; resume --extend deliberately extends its reading.
`info` and `wait`'s done line print `🍴 forked from cc-… · first-turn cache HIT|MISS: read X KT of the
base's Y KT (Z%), wrote W KT`, with ` · warm: no extra cost` appended on HIT: the fork's first completed
call read at least 95% of the base's last
occupancy (input + cache read + cache write of the base's last completed call when it was forked), else MISS
(cold after an hour, or another model); `not measured yet` before that call. A fork that ended before its first
message is forked again by `resume`. A host without `seat_fork` refuses
(exit 8) until Dan's guarded host restart.

**Owned fork-base warmth.** All native seat/pre-pass forks now use the same `capture_fork_account`
rule as Manager forks: keep the base's identity and monthly/annual route on the same model while its
recorded weekly meter is below 90% and at most two hours old. The existing Conductor exception for
unknown/stale room remains. Fresh seats still use the allocator's default. Health `seat_fork_login`
marks this generalization; an older host warns and uses its legacy default until a **warm host restart**.
Resumed forks retain their own route under the same rule, not a later generation of the original base.

Commission with `oc.sh base_warm install` from the primary checkout. Its user timer checks once a
minute. Only subsequent pre-pass starts and sources actually forked by seats or Conductors enroll;
installation scans/migrates no old sessions. Each has an owner, program and an **eight-hour horizon
renewed by real fork use, never by maintenance**. The base's own calls defer its next ping; sibling
cache reads do not prove that its entry was refreshed. After **50 quiet minutes**, the live owner receives one tiny idle-only
Send: reply `OK`, do no work and use no tools. Background waits are not changed. No process is
started/resumed and no Workflowy record is written. Unknown delivery retains its exact UUID for
receipt-only reconciliation, never another Send. Actual ping reads and writes remain in its local receipt and the usage ledger.

`oc.sh base_warm release cc-UUID` is the owner's durable off (automatic enrollment cannot undo it);
`arm cc-UUID [--program '[ap:PROG]'] [--owner ID] [--max-age SECONDS]` explicitly re-arms it.
`status` reads local state and ping usage; `off` disables the timer without deleting receipts.
The existing card/seal projections stop it on program done, halted or sealed; age also stops it.
This is native Claude fork-base retention, **not** blanket OpenCode warming or Conductor cold-wake
policy. OpenCode's one-time `oc_pack.warm` and global `warming: false` stay unchanged; provider
retention differs.

**Armed-wait claims.** A program that has adopted the return loop
([conductor-return-loop.md](conductor-return-loop.md)) also keeps its current native Claude
Conductor's base eligible while the Switchboard holds its waits. The return loop's one reconciler,
run after an arming and at the end of a routed return (never in the keeper's pass), records one
claim per open delivered watch, `watch:ID`, with its program, owner address `conductor:[ap:PROG]`
and armed time, through `retain_wait` in the same per-base file and lock; `release_wait` drops a
claim when its watch closes, and claims on any other base are released. The claims are separate
from fork retention: a wait claim never renews or erases the fork-use horizon, and releasing the
last claim stops only a base that has no fork-use horizon of its own, never an independently
retained fork base. A wait-only record has no invented expiry. An owner `release` stays sticky:
a claim never re-activates it; an explicit `arm` is the only re-entry. Program done, halted or
sealed, and an ended or archived base, still stop it. An UNKNOWN Conductor reading moves no claim;
after a hand-over the claims move to the successor at the program's next arming or routed
return, and the old id is never pinged. OpenCode Conductors are reported
`not applicable: native Claude sender`. The cadence and sender are unchanged: `tick_one` under the
same minute timer, the same fixed idle-only input after 50 quiet minutes measured on the base's
own last completed call, and the same receipts; there is no second sender. Each ping is a real
call whose reads and writes are recorded like any other, in its local receipt and the usage
ledger; a failed warmth observation never holds a job or a return. Provider retention is
measured, never guaranteed. Design, economics and measured evidence: [ap:ZZ3DRF].

**A Claude Manager forks itself (`oc_seat quick --fork-self`).** `quick --fork-self [--forklift]
[--doorbell none|auto|launch|program] [--variant V] [--model anthropic/M] [--login parent|default|LABEL] --row CODE --title T`,
one background call by a Claude Manager, forks that Manager's whole conversation — this turn's reading
included, no cut, warm on the same model and login — into a
top-level quick fork worker: an ordinary `cc-…` seat (role `worker`, the Manager's cwd, model and level
unless `--variant` changes the fork's launch effort, cache kept,
its stored system prompt and agent definitions) with no socket, whose job is the conversation.
**A warm, same-model Manager fork costs nothing you would not pay anyway.** Its calls read the same
cached conversation the Manager's own calls would read if it did the job itself, and branching does
not break that cache ([ap:6A8WFV]). Whenever a job fits a fork, fork it; never weigh the conversation's
size against it. Only a different model, a different login or about an hour idle makes it cold.
`--model anthropic/M[#V]` (Claude only; an OpenCode Manager's fork refuses it) runs the fork on another Claude
model through the same native fork, Opus → Fable 5.2 say, at the Manager's level unless `#V` or `--variant`;
the launch prints one cold-cache line, since its first call writes the whole conversation again (MISS). A quick
fork worker writes its result to a local session-Dock AP (`🍴 Result · ‹title›`) and names that AP-ID first
in its final message; the doorbell prints it for the Manager to read and report. The call pre-creates that AP
(`oc_seat.fork_receipt`: one stub line naming the fork, in the session Dock the cache shows for certain) and
prints its AP-ID on the announce line; it is made before `launch`, since the first message names it, and a
launch refused before the fork exists deletes it. Any doubt or Workflowy failure prints one `⚠️` line, and the
fork creates its own.
`--login parent` follows the recorded Manager login with same-model weekly room; `default` or an enrolled
label overrides that fork only, never its fresh child work ([account admission](#default-for-new-work-immediate-account-selection)).
`wait`, `info`, `steer` and `oc.sh claude follow-up` apply unchanged. The
Manager is found from the script's own environment (`CC_CONTEXT_EXECUTION_ID`, on its own host), never
typed, and its `CC_CONTEXT_BINDING` proves the call to the host (`fork_self_binding`). Refused: a caller
that is not a Manager (a fork never forks), a call the Manager's own main chain does not hold (a Bash
`tool_use` holding `--fork-self` and exactly this `--title`; a `manager-quick` or native subagent shares
its environment but writes its own transcript), a call that already made a fork (`fork_call`), a
Manager past 65% of its window (`MANAGER_FORK_ROOM`: use a fresh quick worker instead, or, in an emergency,
`--allow-high-context`, which forks anyway with one line naming the context), 12 live forks of
that Manager already (`MAX_LIVE_MANAGER_FORKS`, counted inside the seat start lock); then the quota
guard and seat cap. Title `Manager-Session-NNN ▸ ⚡ quick fork worker · T` (a forklift's
`Manager-Session-NNN ▸ 🚜 forklift · T`, label `forklift: true`); labels `kind: fork`, `quick: true`,
`forked_from`, `fork_source: manager`, `fork_point: call`, `manager_session`, `fork_call` (the creating
Bash `tool_use` id), `fork_mode`. Its first message (one text for every fork, `manager_fork_prompt`) says it is a fork doing
one job for the Manager, that the call above created it (shown interrupted, or stopped in its copy) and
must never run again, that its job is what was asked just before that call, and that the quick worker's
`AGENTS.md` is its working rules, carried at the end of that message (the `always` group) with a menu of
two held-back groups. The fork decides as it goes: its own job, a boom, asks, steers, follow-ups or
offers, and zero, one or several quick programs (a full program only on Dan's words), for each of which
it is the Manager. The call gathers the held-back groups beside the start and saves them
(`oc_fork_packet`: *routing*, PARALLEL PROGRAMS, PROGRAM ENGAGEMENT and the two program views; *launch*,
posture, `oc.sh managers`, the codebook, the Project Maps index, the launch and seed-step pages and the
launch doctrine); the fork reads them through `oc.sh seat fork-reads` (the `--forklift` hint asks for both
in its first batch), plans and batches the rest, and routes and launches when called for. None of this is
a new scripted gate: a real blocker means no launch of that program and a line in its report; minor
issues are mentioned there. For each program it launches it writes only that program's records, one
Board-row insert and its seed step's status-page entry, edits no other existing AP and never Residue.
Useful new local APs in the session Dock are allowed, slightly discouraged but encouraged when of clear
value, each opening with the call's stub line (`Created by quick fork worker "‹title›" (cc-…).`, or
`forklift` under the hint). Whatever its route, it ends by filling in its receipt, `🍴 Result · ‹title›`
(`🚜 Forklift · ‹title›` under the hint; pre-created by the call, and renamed 🚜 once the fork launched),
through `oc.sh seat report`, which appends its report with its `Programs:` block and lists the others; its
final message is the receipt's AP-ID, then that same report, and the doorbell prints it. Every fork routes
by PARALLEL PROGRAMS [ap:8TRTVQ] before launching or editing code/shared documentation, on
`oc.sh view --running --records` and `oc.sh view --recent 30 --records` (in its routing group, fresh as it
started) and the clause's git overview, run fresh, not reusing conversation copies.
The opt-in records line gives SkyView, current Briefs, StageConfiguration, quick job and seal from a
bounded cached root-note read; doubtful routing/conflict calls for reading the related purpose/Brief
and job/config as needed. The throwaway fork is meant to spend that context.
Small independent overlaps usually proceed; small requests prefer piggybacking into an already-launched,
unmerged small quick job in the same repository/area, with one writer for a sentence or passage.
The narrow steering exception is one recorded relay of this request to a running program's Conductor
that already owns its subject, instead of launching, and a few minutes' wait for its answer. The clause's
ordinary handover gives that Conductor ownership of a declined request's fresh quick launch, even late;
its separate piggyback offer leaves decline/timeout fallback with the fork, not both. A permission ask
is the third, when the owner must say whether a beside-it launch interferes: a timely go the fork has
read is its launch; silence is not a launch; after the deadline a late answer never names the fork, and
the Manager decides. A reported STEERED pending is not closed by the one-line relay and moves no launch
to the Manager: an ordinary handover stays its Conductor's even late (the Manager launches it only after
telling that Conductor by steer that it is taking it); after a permission ask the Manager launches from
its ready line or says no, when the doorbell's 📥 line says (the inbox's batch, or that wake). No other program
management, HALT answer or restart is granted. Residue, curation, other steering and the rest
of the Board remain the primary Manager's. The final message has a ROUTE line and one-sentence comparison
after its first line; a reported STEERED, WAITING or ASK DAN route exits 0 and is relayed by the
Manager in one line without its own reconnaissance. On "forklift X", that Manager does zero preparation: one
background call titled for its part, a one-line "which title does what" for several, and back to Dan
in under 15 s; any check the forklift can do, the Manager does not. The one exception is a line before
the call naming any ✋ item the forklift's job rests on.
A host without `manager_fork` refuses (exit 8). Only this Manager-fork start also waits for
native input readiness: a background copy's orphan-notice startup result must be followed by an idle
state push (an initialize readback saying idle is not that witness). Within the same `READY_BUDGET`,
one own-turn refusal explicitly confirmed undelivered may be completed once after idle; an accepted
or uncertain Send is never repeated. A definite unsent failure names the fork's own state and releases
its live-fork slot before returning exit 1. The failure-only, empty exact-id marker is beside this
host's socket, in `‹socket filename›.failed-fork-inputs/`; it holds no job/context, is not read by the
fork, and is ignored once any input is accepted. The host record and its one-fork-per-call claim stay
intact. This releases the count rather than closing a possibly still-running startup turn (the host
refuses that close); ordinary seats, base forks and follow-ups retain their existing behavior.

**A Claude Conductor forks itself (`oc_seat fork --self`).** `fork --self --return "[ap:…]" [--return …]
[--note 'short words'] [--max 3000] [--variant V] [--allow-high-context]`, one background call by a program's live bound
Conductor (contract [ap:CCKOJZ] §9.2-§9.6), forks its whole conversation where it stands into a worker that handles
the returns (or the note) as the Conductor and ends with its account; the call prints `🍴 CONDUCTOR FORK …`, a
`⚠️ beside:` line per other live fork of that base (one at a time is doctrine, not a refusal), and at the end
`── account ──`, the fork's last message, the HIT/MISS line and its final context (exit 0 · 2 still running, re-arm
`wait --fork ‹id› --max 3000` · 4 no account · 5 unknown · 6 quota · 8 no usable host · 1 refused, Nothing started).
This note and the Manager self-fork title are the two named inline-only exceptions (Desk-031, [ap:X0ML97]).
Keep them short and one line, single-quoted; an apostrophe is `'\''`. No file or heredoc form: the unchanged
proof refuses when Bash expansion changes the words.
It shares the Manager door's parts (`manager_fork_call` keyed on `fork --self` and the exact `--return`/`--note`
words, `check_fork_room`: past 65% "hand off: your successor forks with a fresh window", the one-call-one-fork check
in the start lock, `fork_self_binding`); the host's `fork_base` admits a `conductor` base on the same binding proof,
its open turn admitted, fork role `worker`, on the login its live generation runs on now. Labels `kind: fork`,
`fork_source: conductor`, `forked_from`, `fork_point: call`, `fork_call`, `program`, `program_core`, `conductor_n`,
`conductor_id`, `returns` (space-separated handles; empty for a note), `variant`, `model_ref` and the launch stamp
(`CONDUCTOR.fork`, `oc_seat.fork_self_conductor`); no socket, `quick` or `registry_n`, no registry row; title
`[ap:PROG]-NNN ▸ 🍴 Conductor fork · ‹returns›` (`· note`); context target the base's Conductor target (0.70 for
Opus). Its first message is §9.6's text (`conductor_fork_prompt`; the quick variant by the root's
`policy.profile`). Left out of the seat cap, counted and refused alike (`oc_backend.conductor_fork`, and the cards
in `check_launch`); the quota applies. Refused in plain words: a Manager, worker, helper, base or fork; a Conductor
the registry does not bind live; an unproved call; a host without `conductor_fork` (exit 8); an OpenCode Conductor
only while `CONDUCTOR_FORK_OPENCODE_RELEASED` is False (released with the return doors: U3 P2, spec [ap:1AJIEE]
§6.3). `oc_seat forks "[ap:ROOT]" [--live] [--all]` lists a program's Conductor forks (live plus newest 10 finished by default);
`fork --base` still refuses a Conductor base. When the base's current wake input is a lane-2 return of a program that
has adopted the return loop (its policy's `return_loop: adopted` with stage 2 live), the same validated call instead
transfers those delivered returns into the engine's serial handling action and, at that action's turn, launches its
attempt 1 itself (the same binding, variant and labels) with the action's stored packet as the common page prompt; the
engine then settles the fork's one page (`ForkLane.manual_entry`, `_start_adopted_manual_fork`). Otherwise the call
is exactly as above.

**A return-triggered Conductor fork (`oc_seat fork --return-action ‹id›`).** The internal launcher form of U3's
return door (spec [ap:1AJIEE] §§5.2, 6.3): the engine's armed return-fork action, resolved read-only from the
engine's store (`conductor_fork_return.resolve_return_action`; the arm lives in the return watch's body, written by
the engine's fork lane `engine/switchboard/conductor_forks.py`, whose detached action calls this door and binds
each attempt's candidate with `ForkLane.proof`, for outside callers `oc.sh switchboard return-fork-proof --id A
--attempt N --candidate K [--json]`), launches one fork of the program's live bound Conductor
whose turn is completed — a Claude base through `oc_claude.start`'s `fork_return_proof` (the distinct proof: never a
`fork_self_binding`, verified by `Host.verify_return_proof` outside the launch lock and by `fork_base`'s third
branch under it, health `return_fork`), an OpenCode base through `oc_manager_fork.start_conductor_return` (the
settled history, the boundary/metadata readback, the action key in the existing claims). Labels add
`fork_point: return`, `fork_action`, `fork_attempt`, `fork_creation_key` and `fork_return_ids` (the JSON-encoded
episode-id list; the manual door's `returns` label stays its own); no fabricated `fork_call`. The first message is
the common packet prompt (`conductor_fork_return.conductor_fork_return_prompt`): the action's stored packet
verbatim, then read, judge, write U1's one return page and stop (`CONDUCTOR PAGE · [ap:PAGE]`). One action makes one
fork: a replay adopts the fork carrying its action and attempt (a different candidate is an input conflict), a lost
launch reply retains the id in the door's receipts (never a second fork), and a base whose turn is open leaves the
action pending (exit 2, no attempt spent). The engine's detached action watches the fork; this call never waits and
rings no doorbell. Operator reference: [conductor-forks.md](conductor-forks.md).

**Fresh seats (`oc_seat dispatch`).** Inside a program every worker is a top-level session started
by a script, never a subagent (Dan's ruling). `oc_seat dispatch --agent ‹cast agent› --socket
"[ap:S]" --program "[ap:PROG]" [--lead] [--variant V] [--target F] [--no-wait]` starts one program
worker, or with `--lead` a lead seat with no seat base, and sends it the one worker line (who it is
and its id, then *read the Primary Worker Clause, then the socket*). An `anthropic/*` cast agent
(`opus55*`, `opus5`) runs on Claude Code: the cast prompt below, role `worker`, cwd `$HOME`, labels
`kind: seat`, `fresh: true`, `seat_role: worker|lead`, `title`, `conductor_id`/`_n`, the quota guard and seat cap.
Every other agent runs on OpenCode: a new session for the installed cast agent with its model and
level, no directory (the server's home folder, so it reads `~/AGENTS.md` as a subagent worker did),
metadata `kind: seat` (OpenCode's `context_status` then gives it the worker's landing target), `fresh: true`,
`seat_role: worker|lead`. Quick agents, the Manager's and the conductor refuse;
`--program` is required. `wait`, `info`, `socket`, `resume` (and `cancel`/`resolve` for `cc-`) work
on what it starts; the socket guard counts it on both backends; `wait` makes no cache claim for it.
A fresh lead seat's helpers fork from an OpenCode helper base or start quick, `--parent-seat` its id.

**The Claude Conductor (`oc_launch`).** A full program starts with `oc.sh quick --full --parent "[ap:SESS]"
--title-file T --job FILE --row CODE --authority-file A --purpose-file P [--brief-file B] --model
anthropic/claude-opus-5-5 --variant ‹level›`: it writes the root, card, job and optional shape Brief, then starts
only the INIT Conductor, which writes its StageConfiguration. `oc.sh launch "[ap:PROG]" --seeded|--resume
--model anthropic/claude-opus-5-5 --variant ‹level› --authority-file A` seats an existing program; `--seeded`
accepts only roots `oc.sh quick` created (`seed.kind: quick | job`), and `launch` takes no `--purpose` / `--owed`.
Both routes seat the Conductor on Claude Code: the same reservation, title, fixed
ignition and one-active rule as OpenCode; before any write the level (required), the composed
prompt, the host and the quota guard are checked; then role `conductor` (prompt **replaces** Claude
Code's: `seat_prompt.compose_conductor_prompt` = preamble, the `conductor` agent body, `agents/AGENTS.md`
adapted, the native Conductor runtime, the context binding), cwd `$HOME`, immutable labels (`title`,
`kind: conductor`, `registry_n`, `program_core`, `model_ref`, …). The launch record is verified
(title, role, model, level, program) before the ignition is sent; Claude's echo acknowledges it. The
registry row is bound with `execution: {backend: claude, id: "cc-…"}` **in place of** the null
`opencode_session_id` line, with the dated comment naming model and level; every reader goes through
`scripts/oc_binding.py` (`row_binding`, `row_session_id`, `is_reservation`: a reservation has no
binding of either kind). `--self-resume` (`oc_self_resume.sh`, unchanged) reads model, level and
target back (comment, else the host record) and seats a new Claude Conductor under the next number
and a new id; a crash is the host's own same-id recovery, and the row stays bound. A busy, recovering,
background-waiting or ownership-unknown Claude Conductor, or one whose host does not answer, refuses
a second launch on either backend (`--force` overrides), except that a stopped predecessor whose own
turn is closed and whose only work is background tasks warns instead, naming the tasks and the successor
that owns its workers; preflight uses the same exception. Title clashes are checked on the host's
labels too. The runtime tells the Conductor to dispatch every worker by script (`oc_seat.sh dispatch`
for ordinary workers and fresh lead seats, `quick`, OpenCode seat bases; no `subagent`), to wait with
background `oc_seat.sh wait … --max
3000` (Bash `run_in_background`, timeout one hour), confirm a waiter for every in-flight worker and end
its turn. `oc_seat.sh wait cc-…` on a Conductor says done only once its turn has ended, no
background wait remains and no wake-up turn is due (the host's `native_wake_pending`: a background
task that ends `completed`/`failed` while the session's own turn is closed makes Claude Code start a
turn for it, and the gap before that turn's `init` is not idle; the wake turn's `init` or `result`,
or a proved exit, clears it; an operator close is not held by it), and prints its last word from a background wake-up (the
host `state`'s `last_synthetic_result`, which belongs to no input) after the ignition's result. `oc_steer` reaches a
Claude target through the host (`oc_steer.claude_gate`): a steer reaches a busy Claude session at
its next tool step; one long-running command delays it until that command ends. A Conductor, worker,
lead seat or helper mid-turn is steered at once through the host `steer` (prints `queued`, then
`delivered` when Claude's echo arrives; still queued after `--deliver-wait`, default 120 s, it says
so and exits 0 with the receipt id, never resent); an idle Conductor, or one waiting in background,
gets an ordinary Send and Claude's echo confirms it; a collected one is resumed first; a
still-scheduled recovery is superseded. `--queue` instead watches in the script and sends when its
own turn ends (`--max`, default 3000 s; still mid-turn means nothing sent, exit 0 for a proven Manager and 2 for other callers; a worker also needs
`--force`). Starting, closing, a settings readback or a recovery's `continue` in flight still
withhold every message (a native retry inside the open turn does not: the steer is queued through it); an idle Claude worker is refused unless `--force`; a Manager conversation is reached only through
`oc_steer --manager`, under the steering rules (`oc.sh managers --help`; any other session through bare `--manager`, the Manager on duty); a host
started before the steer keeps the between-turns rule until its guarded restart. `oc_seal` counts every Claude session of the program on the host (its
program label, or started by one of its sessions): running, background waits, a scheduled recovery,
unknown ownership or a silent host block the seal. `oc_preflight` checks the host and the quota guard
when the Conductor (`--model`, else a Claude newest row) or a cast/seats row runs on Claude, requires
a Claude row's level, and refuses while another Conductor of either backend still runs; the caller's own live
Conductor row is noted and not counted. The boom (`oc_view`),
`oc_peek` and `oc_search` read Claude sessions as they read OpenCode ones (`scripts/oc_claude_view.py`): one
`list` gives every record as a session with its launch-label links and the host's live status (`busy`, `bg-wait`
for background tasks only, `starting`, `recovering`, `unknown`), and each session's native Claude Code transcript
(`native_transcript_path_expected`) gives its history in OpenCode's message shapes, including the words delivered
mid-turn (`user (queued)`, `user (steer)`, a task notification as a synthetic message), from the live transcript
and from the same transcript inside a full original; a trimmed session's live transcript is gone, so the reader
falls through to History's reduced copy (or its full original with `--original`) and names the copy read.

**Seat prompts** (`claude_headless/seat_prompt.py`, appended to Claude Code's own prompt): the quick
worker prompt is a short top-level preamble, the agent body, the quick-worker folder's `AGENTS.md`
and the fresh-seat prompt (`compose_cast_worker_prompt`) a short preamble, the cast agent body and
`agents/AGENTS.md`, each with its OpenCode-only passages replaced by exact anchors (a drifted anchor
skips that override with a loud `DOCTRINE DRIFT` warning and the seat's `prompt_drift` label, never a
refused start; `test_claude_doctrine_drift.py` fails on it), then the native runtime (the `cc-` id rule, helpers, tool names, Bash, background
waits, never `cmd &`; a fresh seat's names `fork --base … --parent-seat cc-…` and quick helpers) and
the context binding. The seat's own id is only in its first message, so seats of one agent share one
system prompt. **D6:** agent files marked `backend: claude-code` are never installed into OpenCode
(`opencode_server.claude_code_only`; an installed copy is removed) and the config check does not
expect them: every `anthropic/*` agent file carries it (the cast's `opus55`, `opus55-xhigh`,
`opus55-max`, `opus5`, `fable51`, `fable51-xhigh`, `fable51-max`, `fable52`, `fable52-xhigh`, `fable52-max`
and the quick `quick-opus55-*`, `quick-fable51-*` and `quick-fable52-*`; not the `-or` twins), so a stray `subagent(opus55)` in OpenCode fails ("agent not
found") instead of billing the Anthropic API; per-token Claude through OpenCode is the `-or` twin. The `conductor`
agent itself denies `subagent` (one permission line in `agents/agent/conductor.md`, removable), so an
OpenCode Conductor cannot start any subagent at all: every program worker starts by `oc_seat.sh`.

Internal wait and non-Manager exit codes: 0 done · 1 error · 2 still running · 3 follow-up at/past the context target · 4 needs
attention (escalation, blocked recovery, launch never ready, input never completed, halted for a usage limit) · 5 UNKNOWN
(ownership or host unreachable; never "done") · 6 Max quota high · 7 seat cap · 8 no usable host ·
9 a Manager's doorbell handed over. `oc_seat.sh wait` is one interface for both backends: an OpenCode
target gives 0 / 2 / 5 (the server cannot be read: never "still running") / 1 (no such session, or
deleted) the same way; 4 is Claude-only (OpenCode has no escalations or host recoveries), and a
socket doorbell's (below).

At a proven Manager CLI notification boundary, running (2) and handed over (9) become clean exits 0, with the plain
outcome first and the exact re-arm only when needed. A successful forklift's reported STEERED, WAITING or ASK DAN
route is also 0. Missing Results, unconfirmed launches, attention and UNKNOWN stay non-zero. Native `oc_claude.wait`,
`do_wait` and `wait_any` retain their numeric protocol, as do Conductors' and workers' loops.

**One Manager holds a doorbell at a time** (`scripts/oc_doorbell.py`). `wait` tells its caller from
its process ancestry: the nearest ancestor is this Claude Code process (`CLAUDE_PID`, its host
execution in `CC_CONTEXT_EXECUTION_ID`, role `Manager` on the host record) or an OpenCode server
(`OPENCODE_SESSION_ID`, a Manager-agent session with no parent and no seat metadata). Only a Manager's
waiter is registered (`~/.local/state/opencode-companion/doorbells/‹target›.json`, under an flock:
the claim, live waiters by pid plus process start time, handovers). A Manager's wait closes every
earlier Manager conversation's live waiter on the same target: that waiter prints `🔕 doorbell on …
HANDED OVER to Manager-Session-NNN …` and its CLI exits 0 on the next poll lap (≤ 5 s), so the earlier
conversation wakes once and is told it no longer holds it; `--keep-others` leaves them. An earlier
Manager arming or re-arming under a newer Manager's claim gets the same handover line and clean exit 0
(`--force` arms anyway, never taking the newer claim). Earlier and newer are the conversations' own
start times (`first_launched_at`, `time.created`), not the `.oc_config.json` number, which names the
newest session; that number (or `--session NNN`) is only the label. Conductors, seats, workers,
helpers and terminals are never registered, never closed and never close a Manager's.

**A doorbell on a socket** (`scripts/oc_socket_wait.py`): `oc_seat.sh wait --socket "[ap:JOB]"
[--max N] [--keep-others] [--force]` waits on whatever job a socket names, so any session can ring
one even on an earlier Manager's own `manager-quick` subagent, which has no id. Same exit codes and
output shape as an id wait (1 = no such socket); the one-Manager registry is keyed by the socket.
The first case that applies: (1) sessions on the socket (`oc_seat.sh socket`): the id wait on the
newest one, a busy one first; (2) an OpenCode Manager's `manager-quick` child started since the
socket was created whose first prompt names the socket: the id wait on it; (3) otherwise (a Claude
Code `manager-quick` child) the socket note itself, **one `node.read` every 90 s**, nothing heavier.
Done (0) = the newest marker heading is a `## Result` or a PARTIAL (a `## Continuation` after it
means the work resumed) and the note is unchanged on the next read, then a done line, the Max quota
line, a rule and the section's last 1500 characters. Liveness comes from the host's live Manager
records: a background `local_agent` task started since the socket was created (Bash waiters are
`local_bash` and ignored), unsettled background tasks, or the Manager's own turn open. No Result and
none of those on two reads 90 s apart (and still no session on the socket; a socket under 10
minutes old is still starting) = 4 needs attention. That signal cannot tell one subagent from
another, so it only ever says "needs attention", never "done". A socket or host that cannot be
read (or an OpenCode server that cannot be, while an OpenCode child is possible) = 5 at `--max`.

`seat_busy` counts a scheduled recovery and unknown ownership as busy. The observation budgets in
`start`/`follow-up` (ready 3600 s, echo 120 s) bound only how long the script watches; nothing is
killed or resent. **Activation:** the host fields above (`labels`, `last_input_uuid`,
`seat_interface`, D2 health, `seat_fork`, `manager_fork`, `conductor_fork`, `MANAGER_REQUEST_ENV` and the fork fields) are
host code, so `--warm` activates a change to them; role-policy JSON applies to the next
fresh launch of each seat role, never to an adopted process.

## Verification and activation

### Durable conversation history — HALT for the Manager

These are operator instructions, **not actions performed by this program**. No host, pane or
OpenCode restart, live-store write or live comparison was performed. Keep dictation saved and
choose a settled moment. Commands below run in WSL from
`/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion`; `<Manager UUID>` is the exact Manager
conversation to resume. Use the state root reported by health (normally
`$HOME/.local/state/opencode-companion/claude-headless`).

1. **Guarded host restart.** Run
   `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_restart.sh --close-idle --resume <Manager UUID>`
   (or queue `oc.sh claude_restart`). Respect a refusal: never force a host replacement or kill a
    session. First activation seeds missing stream ends before serving; later starts use primary-key
    stream lookups and indexed per-conversation event heads, with one reconstruction transaction per
    record. On an isolated **1,070-record / 18,788,580-event** backup (14.70 GB, private empty run
    folders, empty-sid junk retained), process start to socket bound was **16.57 s first / 2.30 s
    second**, versus **18.72 s / 21.10 s** before U4.1. Standalone requeue took **90 ms** (five
    samples, maximum 90.2 ms). This measures host startup, not the entire guarded account-switch,
    native resume or history loading; the first fill and a later older-writer invalidation can still
    pay the old per-stream scan cost. No earlier bind, second writer/connection, TTL or startup
    event-index build is introduced.
2. **Wait for backfill; allow its disk growth.** Read health with
   `printf '{}' | bash scripts/claude_host.sh call health`. Poll `rows_backfill.status` until `complete`, or until
   every set still not complete is named in `rows_backfill.unreadable`; report those execution IDs.
   The U4 in-process copy walk took **244.546 s (about 4 min 5 s)**; the largest session
   (56,855 events, 5,083 rows across scopes) took **11.621 s**, including interrupt/reopen/resume.
   All 106 sets completed: **24,243 rows / 980,159 row_parts, zero unreadable**.
   Checkpointed DB bytes were **550,690,816 before migration → 622,796,800 after migration →
   1,048,047,616 after backfill**: **+425,250,816 bytes (425.3 MB)** for backfill alone,
   **+497,356,800 bytes** including migration. Allow free room for that growth plus SQLite WAL and
   continued event writes; no pruning or compaction is implied. Compared with U2's smaller copy
   (98 sessions / 1,398,046 events), its first open was 1.606 s, rows seed 0.098 s, backfill
   195.850 s, largest 10.843 s, backfill growth 378,707,968 bytes to 934,719,488, second open 0.114 s.
   The pane continues its full replay fallback for any session still building: no flag day.
3. **Read-only live check — before restarting the pane.** Run
   `python3 -B scripts/claude_rows_compare.py --live-read-only --raw-root "$HOME/.local/state/opencode-companion/claude-headless" --sessions all --out-dir /tmp/opencode/dch-activation-$(date +%Y%m%d-%H%M%S)`
   (substitute health's state root if different). This opens exactly one `mode=ro` connection,
   never constructs/migrates `Store`, and holds one `BEGIN … ROLLBACK` around both dumps and their
   comparison. It reports session/scope/row counts, mismatch paths (not values), hashes and a
   private `snapshot-report.json`. Dumps contain private previews: keep them under `/tmp/opencode/`.
   The final U4 **copy-only** check took **274 s**, compared **106 sessions / 285 scopes / 24,243
   rows**, and reported **zero mismatches and zero exclusions**; its DB sha256 was unchanged.
   Exclusions are named with reasons from the same snapshot's row-set status/watermark, read-only
   indexed stdout extents, or an unreadable row/body render; both dumps omit the same named session.
   Reconcile every exclusion with health's unreadable list and report it. Exit 3 fails exclusions
   health cannot name: replay/rows render failures, unreadable row state, rows behind or absent
   (an already-failed comparison keeps its nonzero exit). An unexpectedly building
   set means wait, not an equality claim. Require exit 0 and zero mismatches; a check with no
   comparable sessions fails. On any mismatch or failed check, **do not restart the pane**: use step 6
   and report to the conductor. This live command is for the Manager at activation, not the implementer.
4. **Only after a clean check, restart the pane and reload.** Run
   `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/start.sh restart`,
   then reload the browser tab to pick up U3/U4's `sessions.js`. The quiet gate waits; do not bypass it.
   Existing tabs resync by position, but reload is needed for the new static files.
5. **Cold-open check.** Open the largest Manager (`50a5f467-19b1-4971-9b0a-afa8ac8819e4` on this
   copy) cold. Its first `/api/claude/events` response must say `rowSource: 'host'` and arrive within
   seconds; scrolling up and ⤒ First must still reach the beginning. Live latency and this final
   acceptance remain **unverified until the Manager performs them**.
6. **Failure branch: guarded rollback to the pre-rows host.** Do not restart the pane on a mismatch.
   Use the known pre-rows host commit **`ad938be`**, not U4's `c41cee2` base (which already has rows).
   Without changing the working checkout, prepare its code with
   `mkdir -p /tmp/opencode/dch-pre-rows-ad938be && git archive ad938be | tar -x -C /tmp/opencode/dch-pre-rows-ad938be`,
   then run
   `bash /tmp/opencode/dch-pre-rows-ad938be/scripts/claude_restart.sh --close-idle --resume <Manager UUID>`
   at a settled moment; honor its guard and keep that exported tree while its host runs. The older
   host ignores the additive row tables and health lacks `rows`, so every pane build automatically
   uses replay. Report the mismatch/check failure and rollback outcome; the conductor decides next.
   A later guarded re-upgrade from the current repository re-queues complete sets left behind their
   event logs, without changing their epoch/positions. Never delete the row tables or hand-edit the
   live store. Unit 2's existing rollback safeguards still apply.

**The program now HALTs for activation.** The measured copy proves equality, not that these live
operator steps have happened. The native reader and its warning remain unchanged; the host fallback
has no per-conversation event or memory refusal and requires no manual indexing action.

Offline (no inference):

```sh
PYTHONDONTWRITEBYTECODE=1 /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python -m pytest scripts/test_claude_headless_host.py scripts/test_claude_headless_launch.py -q -p no:cacheprovider
```

Owned U03 native smoke on CLI2.1.299: three short Haiku/low turns, two-turn recall, exact echo,
Write approval/sentinel, genuine model-facing Workflowy ping, Max account and no overage. A
no-user-input same-UUID resume/read-only native get_settings smoke verified Haiku/low and effective
compaction/memory/fast off, watchdog on and absent positive capacity-wait cap. Public controls remain
U04. Both native generations exited0 with owners gone; no production service was restarted.

Workflowy ping does **not** activate/prove U02's 500K-character catalog metadata. Dan's separate idle
daemon/catalog deployment and model-facing large-read gate remain pending per [ap:51LMDW] U02.
U06's Manager UI is prepared; production pane/host activation and Dan's final live acceptance remain
explicit gates in `docs/claude-headless-manager.md`, not a claim made by host health.
