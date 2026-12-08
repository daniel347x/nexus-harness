# OpenCode server lifecycle (WSL)

OpenCode runs as its own **background service** in WSL (`opencode serve --service`, started, registered and
restarted by OpenCode itself): 127.0.0.1:4096, Basic auth with user `opencode` and the password in
`~/.config/opencode/service.json`. Plain `opencode` (and the web app, OpenChamber, CodeNomad) attaches to it.
`opencode service status | start | stop | restart | get | set` manage it.

The command paths below are separate: **`--activate` installs without replacing OpenCode**;
**`--warm` replaces OpenCode while worker turns run**; the default restart requires a quiet
OpenCode service and also restarts its proxy. Warm commands apply once the updated scripts are
installed; they do not require a preliminary cold OpenCode restart. `restart_oc_server.sh --help` prints every
flag; it takes at most one, and an unknown or second one is refused before anything runs.

## Activate changes without a restart

Install this repo's files while sessions keep running, from PowerShell:

```powershell
wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh --activate"
```

Edit the repository copies, commit and push, then run `--activate`. It runs the same throwaway-server check as a
restart **before installing anything**, then uses the same installer for `opencode.json`, `~/AGENTS.md`, plugins
and agents. A failed probe stops with its diagnostic: nothing is installed or reloaded. The previous config is
kept as `opencode.json.bak-prev-sync`; the installer reports which files changed.

OpenCode 2 watches plugins and agent files: copying them activates them automatically, with no reload. Agent
updates reach a running session at its next turn. `~/AGENTS.md` reaches new sessions; existing sessions retain
instructions they already read. A change to **`opencode.json` alone** triggers one `POST /api/location/reload`,
which activates configuration and rebuilds MCP connections without restarting or stopping running turns. On
OpenCode 2.3+, which runs local shells in its process daemon, it **ends no shell**: a background one keeps running
and its completion notice arrives, and a foreground one finishes in its turn (`scripts/oc_warm_handoff_check.py
--reload`, with `--foreground` for a busy turn). On 2.2.x it ended every shell of each rebuilt folder, a background
one with no notice at all ([below](#background-shells-across-reloads-and-restarts)). An
unchanged config causes no reload, even when other files changed. Immediately after a reload, a step can lack
MCP tools until they reconnect; this is why plugin/agent-only changes never reload (an agent or plugin hot-load
replaces only its own state and ends no shell).

The metadata-only `openai-usage-tap.ts` keeps its filename and plugin ID, so this overlay replaces the old
response-owning tap, rather than installing a second observer. Its new hook inventory reaches the next prepared
call of an existing session. An already transformed in-flight body keeps its old wrapper; a request whose HTTP
middleware was already selected keeps that middleware even if the live response-hook registry changes before its
headers arrive. A hot load is not an attestation that an old body was upgraded.

`--activate` does not check sessions, wait for quiet, ask for confirmation, change service settings or touch the
proxy. Its output says whether it reloaded and why, and what still needs a restart. OpenCode silently drops a
malformed config and can then bypass the payload proxy, so the throwaway-server probe stays in front of every reload.

**A real OpenCode restart is still needed for** the OpenCode binary, service environment changes, and the
`mcp-fetch-timeout` fetch wrapper, which is installed once per process. Proxy code needs **only a proxy restart**,
not an OpenCode restart; `--activate` does not activate proxy code. Use `--warm` below for these
OpenCode process changes while workers run, or the default guarded restart when a quiet restart is intended.

## Warm restart and binary upgrades

```powershell
wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh --warm"
```

`--warm` runs the same throwaway-server probe and installer, asks the old service for a **PTY handoff**
(`POST /api/experimental/persistent-pty/handoff`), then sends **SIGTERM** to the exact old service and waits for its
exit, without a drain deadline or escalation. Only after it exits are service settings applied, the handoff ticket
published where `opencode service start` reads it (`~/.local/state/opencode/service.json.pty-handoff`, OpenCode's
own client format; after the settings, because `opencode service set` deletes it), and `opencode service start`
called. Native `opencode service restart` can escalate to SIGKILL after about five seconds and never hands off; the
warm route deliberately does not call it. The default guarded restart below hands shells over the same way.

OpenCode 2 resumes interrupted turns itself at managed-server boot, usually within seconds, with a restart notice
and up to ten durable attempts per turn. **With the handoff, shells keep running** (OpenCode 2.3+, which runs local
shells in its process daemon): the new server claims the daemon (the ticket lasts 120 s), takes back each running
shell, settles a foreground call of an interrupted turn as moved to the background, and delivers each completion
notice as usual, an idle owner's included. **Without it** (an older binary, no route, a refused, timed-out or expired
handoff: the capability is checked, never the version) shells in flight are cancelled (`Command cancelled`), as
before: a long test run may need to be redone, and an **idle** session whose background shell was cancelled is not
resumed by OpenCode; the strand sweep wakes it ([below](#background-shells-across-reloads-and-restarts)). One line
says which path ran (`Warm path: PTY handoff.` or `Warm path: no PTY handoff (‹why›)`), and after the start one more
whether the new server lists every handed background shell job (no job list shows a foreground call, though it is
handed over too). The route is experimental upstream and may change without notice:
`oc_upgrade.sh --check` flags a move (WR-03), and `scripts/oc_warm_handoff_check.py` proves the handoff on a
throwaway service (`--guarded` for the guarded restart, `--fallback` for today's path). Resume is not an exactly-once guarantee for outside effects;
agents inspect what happened before repeating work. A resumed step can lack MCP tools until they reconnect. The
installed agent instructions tell it not to stop: make one short shell wait and look again on the next step.

The master config switches OpenCode's worktree snapshots off (`snapshots: false`, P4 §7,
[ap:XH67GS], approved by Dan). This takes effect at the next Manager-owned OpenCode restart.
It removes OpenCode's own file-edit undo in the terminal interface, not Git worktrees or Git history.
That restart removes the old snapshot store while the service is down, without deleting session rows.
The candidate probe opens a private session and edits a fixture file between two native capture attempts,
checking that disabled snapshots write nothing and the same session still reads back, without a model call.
The full edited-turn and old-diff/undo check across removal remains an activation check on a throwaway
server: a missing historical snapshot must give the native typed error and a later edit must still work.
Workers never remove the live store.

At the first planned restart after History's first Keep trim, the Manager adds `--compact-store`
(for example, `restart_oc_server.sh --warm --compact-store`) for the one offline `VACUUM`.
Use it again only when the census raises `file_divergent` for OpenCode. It runs after the exact service
stop and before ticket publication and start; neither `--check` nor `--activate` maintains the live store.
The measured copy and handoff margin are recorded at [ap:XH67GS]. A maintenance error is reported but
does not leave the service down. No extra deadline, confirmation or progress registry is added.

The only session refusal is a **running OpenCode Manager conversation**, named with its session ID and how to go
on: end that Manager turn and rerun. `manager` and `manager-gpt` are the Manager agents; `manager-quick` is a worker
subagent, not a Manager conversation. Idle Managers, workers and Claude Code Managers do not hold the restart.
From inside an OpenCode Manager, queue `oc.sh restart --warm` as the last action and end the turn. The detached
worker waits, within `--timeout`, until no OpenCode Manager turn is running (that one included; an unreadable service
keeps it waiting), then invokes the warm script once; it never waits for workers. A Manager turn still running at the
timeout ends it with a TIMED OUT popup that names it; a restart that meets another restart's lock says NOT RUN.

`bash scripts/oc_upgrade.sh [VERSION]` (and `--rollback`) uses this warm route automatically. Its pre-upgrade check
refuses only running OpenCode Managers; `--check` also verifies the native boot-resume path, ten-attempt limit and
restart notice in the candidate source. No binary upgrade or restart is done by `--check`.

**The proxy is left running by OpenCode `--warm`.** Binary changes do not need a proxy change. To activate
**proxy code alone** with OpenCode sessions running, after this revision is installed:

```bash
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/proxy/oc_payload_proxy.sh restart
```

This independent restart has no fleet-idle/quiet check and does not replace OpenCode or its sessions. The successor
receives a reference to the **same SO_REUSEPORT-enabled kernel listener/accept queue** over a local Unix FD handoff
before the old acceptor retires. Queued connections, incomplete HTTP headers, streams and pre-byte retry/backoff
remain admitted; the old process finishes them **without a drain deadline**. Main keeps serving until its watcher
requests listener shutdown, freezes new foreign observation completion obligations, then drains accepted calls and
the finite own observer FIFO. It persists an honest final snapshot and exits while the successor keeps accepting work;
earlier unresolved/recovering needs and their witnesses transfer without inventing resolution or coverage. An aborted queued accept or
another request's failed handler dispatch does not end unrelated admitted work or bypass that flush. No model timeout is changed.

**The one installing transition is different:** an already-running legacy listener has no handoff capability and
was not bound with SO_REUSEPORT. The script explicitly prints `legacy stop/start`; that one transition can interrupt
existing calls as the old implementation did. After Manager activation, later restarts print `handoff`. Do not claim
that the currently running proxy has the new behavior before that installation. Before a legacy replacement starts,
the shell waits for the exact old task group and captured listener to release: a zombie leader or empty cmdline is
not whole-incarnation exit. Newcomer readiness positively names its PID and listening socket; modern handoff keeps
the incumbent's exact socket inode. A failed second launch after a real legacy stop reports **DOWN after stopping
the old PID**, never “existing processes were not replaced.” An initial bind/capability failure constructs
no observer and leaves the healthy old instance untouched; a modern listener without its FD broker is not silently
replaced by a distinct competing accept queue. `start` remains idempotent; `stop` drains every tracked generation
without escalation/deadline. `status` lists current/draining PIDs and real listeners; `/_proxy/status` reports the
answering `pid` and `listener_inode` (unchanged across a warm handoff).

Observation snapshots are independent: `opencode-payload-proxy/stream-epochs/<proxy_epoch>.json` contains that
writer's own unresolved rows, native checkpoint and positive foreign-resolution proofs. The old
`stream-unresolved.json` remains readable. Foreign rows are not re-owned by successors, so a stale adoption cannot
resurrect a positively resolved original. Short snapshot I/O transactions give coherent acknowledgement/proof
release; no lifetime persistence lock waits for an old drain. Checkpoint v3 binds exact needed exchange keys to
their retained native witnesses. Immutable birth descriptors freeze the primary tail before local forwarding;
new foreign needs never rewind it. Exact usable certificates seed scoped recovery. Uncertified v1/v2/v3 or stalled
old living peers require actual durable recovery, not their next checkpoint: cooperative native/recovery slices
alternate with FIFO consumption. An ephemeral packed session-byte index scans an uncertified skipped prefix once,
then rereads only needed session records (including cross-epoch execution ends); it retains offsets, not raw bytes.
The separate `native_checkpoint.recovering` entries transfer unfinished bounds and explicit unavailability. They
are not `needs` certificates, and a primary EOF cannot certify skipped/pruned witnesses. Subsequent certified
restarts skip unchanged bytes. Reduction uses changed exchange/native scope indexes; unchanged authorities skip
fact merges/proof scans, and unchanged durable state skips checkpoint construction and serialization.
Each living original epoch separately serves its current immutable physical/retry cells on a process-local Unix
observation socket until its admitted calls finish. The answering successor polls these endpoints off-path, outside
snapshot transactions, and publishes all drainers' exact current upstream attempts/backoffs through ordinary status
and the shared info/boom/wait formatter. This observation-only channel reads no model socket, performs no native
scan or disk transaction, and remains available when semantic/native enrichment blocks or its worker dies. It owns
no foreign durable rows. The original worker publishes its endpoint identity before semantic/native startup, using
no native cursor progress; neither listener startup nor status/relay paths wait for this original-authority write.
The same endpoint supports rolling old/new observation protocols. An unnamed passive reader receives full JSON
immediately, without first sending anything. Updated clients bind an ephemeral abstract Unix source address with
the `oc-stream-request/` prefix and send one newline-framed revision request; that declaration avoids a timing guess
between a delayed modern request and a passive reader. It is only a protocol hint: same-user kernel credentials and
exact PID/start/epoch checks still establish the original incarnation. An intermediate unmarked revision request
already pending at accept can also reuse a revision; a late request receives a full reply. Write-side shutdown and
off-path request draining prevent that late request from resetting an old reader's complete response. Updated
readers also accept strict complete valid JSON followed by an old send-first owner's close reset, but never partial,
malformed, wrong-incarnation or uncached/mismatched unchanged replies. Unchanged revisions omit stream projection
while refreshing queue/progress and safe error facts. Stopped readers retain the existing observation-only I/O
timeout; no relay, model-work, native-recovery or own-FIFO completion depends on them. Working IPC by itself proves
neither faithful recovery of old queued enrichment nor permission to discard an old process, snapshot or witness.
Known duplicate typed provider witnesses participate in one ambiguity decision across
original epochs, including reload; distinct witnesses and independent positive execution ends still resolve exactly.
Checkpointed typed wire-competition dependencies outlive a resolved competitor's display row/final endpoint while
an unresolved or pending decision needs them; they never re-own or resurrect that competitor's original stream.
Retirement freezes foreign completion work, not this transfer: later observed pending scopes still retain needed
wire scalars without adding recovery obligations, certificates or a wait for the peer. A newly admitted decision
also revisits its known scope if an earlier resolved row's wire index was previously released.
Proofs for live-discovered endings require an exact original-source acknowledgement, including through two-phase
dead-owner compaction: an empty older snapshot may predate the admitted work and cannot release its positive proof.

Immediately before that replacement starts, this lifecycle alone runs native-observation retention. It keeps seven
days and the evidence-night epochs overlapping **2026-11-05T00:00Z–2026-11-07T00:00Z** (the whole epoch, permanently
for this evidence review). An eligible epoch has only completed, durably checkpointed native files and every native
writer PID is absent; a retired plugin generation, old mtime or “restart began” is not proof its process finished.
Native read/checkpoint cycles hold shared cleanup leases; collection requires exclusive read exclusion and matching
durable EOF coverage from **every live consuming proxy epoch**, including drainers. Unknown/legacy active readers
keep evidence. A living proxy alone does not finish a native epoch or license collection. Unrelated byte EOF predating
a newly final need is not its witness certificate. That candidate stays recoverable until scoped off-path recovery/reduction
durably carries the exact need/witness or positive proof; the same otherwise eligible raw epoch can then be deleted.
Dead snapshot compaction
applies positive exact-identity resolutions to source files durably before releasing their proof carriers; empty
acknowledgement authorities remain, and no active epoch's snapshot is rewritten by another process.
No retention runs on ordinary start/stop or while an observer ticks. A missing/lagging checkpoint or uncertain
owner leaves evidence alone and prints one fixed-code observation warning; restart still proceeds. Successful
collection adds no output beyond the lifecycle's one path line. Never clear native directories by hand while the
proxy runs. Unresolved relay facts and needed scalar witnesses are not aged out; retention is not a hard disk cap
or a policy for usage/request logs.

This staged U2 also changes the metadata-only tap. After integration, the Manager installs it with
`bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh --activate`
(unchanged config: no config reload), then separately performs the installing proxy restart shown above.
The tap shares one process observer across locations. Its subscription transfers before an owning plugin scope is
released; shared session/step/gap state and the actual generation/hash continue until the last attachment retires.
Intake selects and admits scalars without waiting for off-path session identity lookup. Before scope return, an
event-only private RPC marker crosses the same volatile bus and fences the old subscription's received backlog into
scalar admission. Cleanup waits for that positive boundary, not a count, quiet interval, lookup, writer or native work;
the marker is ephemeral and never retained as a native fact. The survivor was subscribed before this boundary.
Next prepared-call headers name that actual observer, not necessarily the newest attaching module's file hash.
A new global owner cannot remove pre-fix subscriptions already loaded without that owner. Normal plugin source
hot-load must dispose those old scopes; `--activate` alone is not evidence that this happened at every loaded location.
Offline scoped-disposal/module tests establish the new ownership behavior, not installed-binary hot-load success.
Confirm the actual loaded generation/hash/state after installation; a real OpenCode process replacement under the
existing Manager procedure is an alternative when old loaded ownership cannot be established, not a new unconditional
`--warm` requirement or automatic restart. No worker installs, reloads or replaces the live process.
Verify the answering PID/listener, plugin/proxy hashes, a fresh call and
a later prepared call of a settled existing session, usage and `/_proxy/status`; a later warm restart keeps the
same listener inode while its old calls finish.
The proxy's relay alone reads responses; its off-path observer writes usage and exact relay-ending facts.
Unbound exchanges say `native step binding unavailable`; observation never interrupts, retries or replays work.
After activation, verify `observation.worker_state` is `observing` **and inspect progress**, not just liveness:
`observation.progress` reports queued jobs/entity bytes, in-flight kind, oldest pending clock/age, offered/consumed
counts and last-consumed clock. `native_catchup` and `recovering_needs` distinguish outstanding native/recovery
work; an unparsed Responses row says semantic `pending`, not outside-route coverage. These are observation-only
scalars with no automatic action or latency threshold. Normal post-restart success should add no
observation line to info/boom/wait, while old unresolved endings retain their restart qualification. If the worker
fails, `observation.worker_failure` and one proxy-log line give only exception type, fixed location and clock.
A recoverable per-job exception instead leaves the worker running and publishes `observation.job_failure`
(type, fixed job location, clock and cumulative count), also attributed through a source's live/durable writer.
Neither retains an exception message, traceback or model content. The
relay continues and stops feeding that failed consumer. Its live observation endpoint still exposes later exact
physical endings through the successor while unrelated calls remain admitted; `observation.sources` and each
affected row's `observer` attribute retain the failed source epoch/PID/type/location/clock. Unavailable observation
IPC qualifies last facts rather than declaring healthy emptiness. A final failed-worker snapshot retains physical endings
using only its last committed native cursor/witness bundle, never uncommitted native progress. Persistence marked
`written` describes the last successful write, not continued parsing/native coverage. A legacy failure may have no
recoverable cause/time. Do not count quiet after failure
as a healthy no-failures window: begin a fresh evidence clock at the Manager's next chosen proxy activation after
confirming the observer is running, and retain the earlier qualified evidence rather than claiming a stall cure.
The historical stall's cause remains unproved until real post-activation evidence is reviewed. Rollback, if the
Manager chooses it, restores known plugin/proxy file versions and uses these same separate installation boundaries;
there is no automatic rollback or work replay.

## Background shells across reloads and restarts

OpenCode delivers a background shell's completion notice from inside its own process, so whatever ends that process
without a handoff (or, on 2.2.x, a folder's services) ends the shell **and** the notice. A Conductor idle on
`oc_seat wait`, an `oc.sh timer`, or a worker's background test run is then never woken (11-07 03:37 warm; 11-08
18:45, 19:55, 20:22 config reloads):

- **Config reload, on 2.2.x** (`--activate` with a changed `opencode.json`, or any other rebuild of a folder's
  services): the shell is killed with the fiber that would notify; the job settles `cancelled` in OpenCode's live job
  list (`GET /api/experimental/job`) while its durable row still reads `running`, and the owner hears nothing. On
  2.3+ a reload keeps the shell and its notice.
- **Process restart** (a crash, a reboot, or any restart when no PTY handoff ran: the guarded restart,
  `oc.sh restart`, `--warm`, `oc_upgrade.sh`): at boot OpenCode admits `Command cancelled because the server restarted` with
  `resume: false` (`session/execution/restart.ts`: "Restart notices must not revive idle owners"). It waits in the
  session's inbox (`session_inbox`) for a run that never comes; only sessions that were mid-turn are resumed. A
  restart that hands off keeps the shells, so their own notices arrive and the sweep finds nothing.

**The strand sweep** (`scripts/oc_strands.py`, `oc.sh strands`) finds both from those two records, whatever caused
them, and sends each owner one labelled notice (`🔁 RESTART NOTICE from the harness's strand sweep … not Dan`)
naming the shells and asking it to re-check its workers and re-arm only what it still needs, as the lost notice
would have woken it. A reload loss reaches a busy owner too, at its next step; a held restart notice needs a wake
only when its owner is idle. A ledger (`~/.local/state/opencode-companion/strands/ledger.json`) keyed by the job id,
which both records share, notifies each loss once, also when OpenCode re-announces a reload loss at its next boot;
each notice's native `msg_` id is recorded before the send, so a lost reply is resent with the same id and admitted
once. Unreadable records mean no action. `restart_oc_server.sh` runs the sweep after a config reload and after
every restart (about 12 s); a systemd user timer (`oc.sh strands --install`, every 2 minutes, `--status`) covers a
crash and a folder released late. The first sweep with no ledger records older losses as found; `--install`
records all of them. A normal sweep prints nothing. Not covered: native subagent notices need no cover (their
observer is global: a reload keeps it, a restart resumes the child and wakes the parent), and image jobs.

## Guarded restart

Install this repo's files and restart, from PowerShell:

```powershell
wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"
```

The script:
1. Checks that the Workflowy MCP daemon the config dials (the Windows-hosted daemon) is reachable. If it is not, it
   warns loudly and restarts anyway (the agents stay reachable); the run then ends `READY WITHOUT WORKFLOWY MCP`
   instead of `READY`: start the daemon, then restart again.
2. **Checks the candidate config** on a throwaway `opencode serve` (port 4098, its own config, data and state homes,
   its own password): a configuration diagnostic, a plugin of ours that fails to load, or a repo agent missing from
   `/api/agent` refuses the restart. A plugin that is not ours (not in the repo's `plugins/*.ts`), when that is the
   only failure, is moved aside to `~/backups/opencode-foreign-plugins-<date>/` and the check is repeated; the restart
   then continues. OpenCode itself does not reject a bad config: it drops the bad value (or the whole file, if the
   JSON is malformed) and logs a warning, so this check is where a mistake shows before it costs a session. An unknown
   top-level key is ignored silently and no check can see it.
3. Refuses if any session is running (`/api/session/active`).
4. Installs `config/opencode.json` (the previous copy kept as `opencode.json.bak-prev-sync`), `plugins/*.ts` and
   `agents/agent/*.md` (into `~/.config/opencode/agents/`), and the worker instructions `agents/AGENTS.md` into the
   **home folder**, `~/AGENTS.md`, removing any global `~/.config/opencode/AGENTS.md`. Copy-only otherwise: never
   deletes a file. Why home: OpenCode reads `~/AGENTS.md` as a project instruction file for every session located in
   home (every conductor, seat, helper and worker), and never for a session outside it, such as the Manager's in
   `manager-sessions` on `/mnt/e`, whose prompt is the `manager` agent's body (`agents/agent/manager.md`).
5. Restarts the payload proxy when a provider routes through it (first: its drain has no deadline, a handoff
   ticket only 120 s).
6. Asks the old service for a **PTY handoff**, as `--warm` does. With a ticket: SIGTERM to the old service and a wait
   for its exit, then the service settings (port 4096, hostname 127.0.0.1, `UV_PROJECT_ENVIRONMENT=.venv-wsl`), the
   ticket published, and `opencode service start`: every shell idle sessions still run (a Conductor's `oc_seat wait`,
   a background test run) passes to the new server and keeps running, and its completion notice arrives as usual.
   Without one (an older binary, no route, a refusal: the capability is checked, never the version), today's path:
   the settings, then `opencode service restart`, which ends those shells. One line says which ran
   (`Restart path: PTY handoff.` or `Restart path: no PTY handoff (‹why›)`); `oc.sh restart`'s pop-up shows it.
7. Waits for a new server process and a connected Workflowy MCP; after a handoff, one line says whether the new
   server lists every handed background shell job.
8. Runs the strand sweep once: idle sessions are not "running", so step 3 does not wait for a Conductor idle on an
   `oc_seat wait`; a restart without the handoff cancels that wait, and the sweep wakes the Conductor
   ([below](#background-shells-across-reloads-and-restarts)).

`--check` runs the isolated candidate check without installing or restarting the live service. The same foreign-plugin
move-aside applies, so a check is not blocked by a plugin that is not ours.
Before probing, the script can regenerate the repository's `agents/agent/manager-quick.md` from
`quick-worker/AGENTS.md`; inspect/commit any generated change, never edit the installed copy.
Candidate acceptance is not no-click execution certification: see
[unattended execution readiness](unattended-execution.md) for fresh tool receipts and route checks.

MCP connected is not tab-registry proof: use Workflowy's `system.broker.status` for that.

A Workflowy cache reset is separate and lives in `workflowy-nexus-mcp-tools/scripts/`: restart the Windows MCP
daemon through its own deployment procedure. A planned daemon restart does not itself require replacing
OpenCode; a changed tool catalog needs the affected client connection/catalog refreshed.

## The service's environment

`opencode service start | restart` starts the new server with the environment the start builds for it, under the
service's registered env (`opencode service get`; it wins), and every OpenCode shell, terminal and MCP child inherits
the server's. Every restart (`--warm`, the guarded one, `oc.sh restart`) runs its service commands on
`service_env.service_environment("opencode")`: the systemd user manager's environment, less every name a runtime's
namespace claims, the names `config/native_surface.toml` declares for `opencode`, and a built `PATH`. Nothing is
copied from the calling shell, so no name of a calling session reaches the server, its shells or its MCP children,
whatever a future version calls it. One names-only line records the build (counts and whether the manager had to be
read from the starter). `start_after_reboot.sh` starts the service and the proxy through the same builder. The
upgrade smoke probe can also start a missing service, so it runs `service_env.py --service opencode` too. Nothing
needs stripping by hand.

## Claude host: a different warm boundary

[Claude host](claude-headless-host.md#choose-the-operation) code changes use
`bash scripts/oc.sh claude_restart --warm`, including during a Claude Manager turn. Kernel-held
FIFO input and append-file output let every host start adopt readable live generations automatically,
with the same native PID, UUID, generation, account and binding; no Manager continuation or notice is sent.
Required callers wait through the gap; observers or an old context helper can briefly show UNKNOWN.

The host automatically probes each newly observed CLI binary identity without login, tools or a model call.
Failure warns and launches future processes on pipes, never refuses work or disqualifies existing channel
generations. Detected disk-full channel failures release when space returns. A live FIFO session the host
cannot read waits for a compatible host or the by-hand `kill <exact pid>` exit, not a second writer.

A Claude Code binary update alone needs **no host restart**: only future processes use it. Prompt, settings,
role and MCP launch-snapshot changes also need a new native process; warm adoption preserves old snapshots.
The default **guarded Claude restart** remains for Move everything now and rollback
to code without the channel reader. Neither OpenCode activation nor its warm restart replaces that host.

Tests (WSL): `python3 -m pytest scripts/test_opencode_server.py -q`.

Scratch activation checks can set `HOME` to an isolated home (including its own `.config/opencode` and a
`.opencode/bin/opencode` symlink to the binary), `OPENCODE_BASE` and `OPENCODE_PASSWORD` to their scratch server,
and `OPENCODE_PROBE_PORT` to a separate unused probe port. Give that server its own config, data and state homes;
these overrides do not change the default live paths or ports. Use neither 4096, 4097 nor 4098 for scratch servers.
Scratch managed-service checks also set `OPENCODE_SERVICE_PORT` to their own port; its default remains 4096.
