# Conductor bookkeeping: one page, one command

The Conductor or its fork reads the return, decides its disposition and writes
the next assignment. `scripts/conductor_bookkeeping.py` carries that decision;
`oc.sh step` and `oc.sh handoff` are its public adapters. They do not choose a
worker, accept work, classify old prose or execute a return policy.

Toolkit owners remain [When a worker returns](https://workflowy.com/#/a1b2c3d4),
DISPATCH SCHEMA [ap:Y4DHSH], History you may inherit [ap:IABDLR],
ConductorState [ap:U0PDIS], Handoff [ap:Q7LJJB] and Conductor Report [ap:USCX03].
Those pages own judgment and routing; this file is the operator form and recovery
reference, not another copy of their decision rules. Card behavior remains in
[program-cards.md](program-cards.md).

Script-only installation needs no service restart. Each existing program adopts
the commands by its own DECISION; installing them changes no running program's
settings, fork policy, cast or standing-seat routing. Existing manual commands
remain available, not mandatory duplicate work after a scripted effect succeeds.

## Commands and background waits

```text
oc.sh step PAGE [--max SECONDS] [--dry-run] [--json]
oc.sh step --pack [--dry-run] [--json]
oc.sh handoff PROGRAM --file ABSOLUTE_PATH [--dry-run] [--json]
```

Run through `bash scripts/oc.sh`, or its absolute repository path. Execution is
the default: there is no `--apply`, extra confirmation or permission mode.
`--dry-run` reads and prints the plan but writes no domain effects or persistent
operation files. `--json` exposes the same plan or receipt facts.

`step` includes the existing owner's wait. Run it in the caller's background
shell, with a shell timeout covering bookkeeping and the chosen wait bound:

| Work | Command | OpenCode shell | Claude Bash |
|---|---|---|---|
| Seat | `bash scripts/oc.sh step "[ap:PAGE]" --max 3000` | `background: true`, `timeout: 3600000` | `run_in_background: true`, `timeout: 3600000` |
| Relay | `bash scripts/oc.sh step "[ap:PAGE]" --max 6900` | `background: true`, `timeout: 7200000` | `run_in_background: true`, `timeout: 7200000` |

Timeout values are milliseconds and examples of covering timeouts, not new caps.
Omitting `--max` uses 3000 seconds for a seat and 6900 for a relay, including each
target of a fan-out. A supplied integer bound passes unchanged to every wait
owner. It does not change effect identity or cause another start. The receipt
prints the effective bound and exact re-arm command; arm remaining waits before
ending the Conductor's turn. Still running and unknown are not done. This
caller-owned wait is the path of every program that has not adopted the return
loop, and its receipt says `Wait owner: caller`.

**An adopted program** (its own policy says `return_loop: adopted` and the
Switchboard has it in stage 2: [conductor-return-loop.md](conductor-return-loop.md))
runs the same command, with the same `--max`, in the **foreground** as its one
bookkeeping call, under a covering shell timeout (Claude Bash: `timeout: 600000`).
After the starts and their ids are recorded, the step hands every target to the
Switchboard (`oc.sh switchboard return-arm`) with the same `then`, `on_return`
and bounds, and returns once custody of every target is acknowledged:

```text
Wait owner: Switchboard
```

`--json` lists the watch ids under `waits.watches`; no completion has been
observed yet, and no second observer runs for those targets. When custody is not
acknowledged for every target, the receipt keeps `Wait owner: caller`, records
`arming_failure` (`reason`, and `missing` targets), and the same call continues
with the bounded caller-owned waits above and their exact re-arm commands; no
job is started again. A foreground timeout shorter than the bound ends only that
observation, and the same command run in the background resumes the operation.
A page that starts nothing acknowledges its clock-only or explicit-wait custody
the same way; with no such obligations it acknowledges an empty watch list,
without an `arming_failure` or a caller-owned wait.

Wrapper exits: `0` completed or a successful preview; `2` malformed input or
failed preflight; `3` incomplete or uncertain work requiring reconciliation;
`4` definite execution failure; `5` an observation-unknown result on the step
adapter. The receipt retains raw child exits and text. A native wait's `2` or
`5` is not a successful completion.

Both commands read the complete archive-inclusive cached inventory before
planning. An explicit `note: null` is an empty note in either scry transport,
including on grouping nodes. Missing note fields, other non-string values and
truncated trees remain inventory errors.
The inventory includes the program's earlier-record Docks, discovered
through the existing links and read archive-inclusively, oldest first; an
earlier-record Dock that is named but cannot be read is a preflight failure,
and a discovery source that cannot be read is reported on standard error
without stopping the plan. The cut ledger's recorded placement comes back with
the inventory, and the history reader re-homes each moved row at its recorded
original parent and sibling order — one virtual placement that `rows`, `below`,
`path` and every other ancestry consumer sees. A retained archive root that a
recorded placement names as an anchor comes back with `retained_anchor_order` —
witnesses read from the root's own archive export and the placement event's
cited snapshot — and the reader stands it at its witnessed gap among the live
siblings before those decisions: NEXUS serves archived subtrees after the live
children, a display projection the reader never mistakes for chronology, and
evidence that fails a check keeps the anchor's dependents unplaced with the
named reason. A moved row without usable
recorded placement is the named `history_unreadable` failure, never a root or
creation-time guess. An older cut can be attested from a retained pre-cut
inventory snapshot: `bash scripts/oc.sh archive_cut "<program>" --attest-dock
<dock handle> --attest-snapshot <snapshot.json>` prints the placement event as
a dry run (the placement is as of the snapshot; the window up to the cut is
unobserved), and adding `--attest-apply` appends it to the cut ledger. If
Workflowy refuses `node.scry`, preflight reports
the daemon's error code and message, not a missing inventory root. A refusal
during initial preflight makes no bookkeeping write or launch.

## The return page and HOME

After any recipe-required dispatch or gate header, write these headings once,
in this order:

1. `## What came back`: returned socket, version and outcome.
2. `## Decided`: actual rulings, their authority and explicit dispositions.
3. `## For the next seat`: the substantive assignment or author briefing.
4. `## If it happens again`: the deciding seat's current lesson, or `None.`
5. `## For the human`: the account copied into this page's tagged human child.
6. `## Run`: exactly one fenced YAML block with top-level key `run`.

A required DECISION retains its existing home, gate and content. A routine return
is normally the next assignment's socket, not a routine DECISION or a separate
fork account.

In a program that has adopted the return loop, a fork the fork lane starts writes
one such page with `producer: {kind: fork, base_session: …}` and, inside
`## Decided`, one fenced `conductor_fork_return` mapping (`schema_version: 1`,
`action`, `attempt`, the ordered `returns`, `wake`, and a `question` only for a
`manager` or `dan` wake). It ends its turn with `CONDUCTOR PAGE · [ap:PAGE]`; the
engine validates the page and runs its operation through the same executor
([conductor-forks.md](conductor-forks.md)).

**HOME** is an ordinary AP titled `Conductor return · ‹operation id›`, beside
the first socket in ordered `run.returned`. If that socket is inside the next
blinded reader's own socket or dock, put HOME beside that container. Its header is:

```yaml
conductor_return:
  schema_version: 1
  program: "[ap:PROG]"
  operation: "return-17"
```

Use HOME for a routine return that creates no next socket, or whose next reader
is blinded by `context: clean-room`, declared blindness or applicable
`reads_forbidden`. The no-job form uses `next.mode: none`, `start: null` and needs
no nonexistent worker recipe header. The blinded form uses `create`, never
`self` on the mixed page.

The narrow typed `conductor_return`, `conductor_log` and `conductor_run` records
are administrative: not execution rows, leaves, `covers` or synthesis sources,
not replacements for a required DECISION or accepted handoff, and not containers
into which existing execution records may be moved.

### Return form

The following is an invented illustration, not a record, starting point or
default assignment. Replace every handle, native id, agent, job and ruling with
the program's actual authored values. It shows a quick self-mode socket; a full
self-mode socket instead keeps its complete `dispatch` at the top, once.

Its seven `### …` labels under `## For the next seat` are grammar, not
illustration: `oc.sh step` checks a quick assignment, and an existing quick
socket it adopts, for `Task`, `Purpose`, `Materials`, `Known`, `Readings`,
`May change` and `Bring back` as literal headings (any level, exact text) and
refuses the step without them. What goes under each stays free, a line or a
page; explanations and extra subheadings go beneath the heading, never into its
text, so `### Purpose and definition of done` is refused.

<!-- return-example:start -->
````markdown
session_role: IMPLEMENTER

## What came back
[ap:RETURNED] at rev 1 supplied the fixture loader; its targeted check passed.

## Decided
The fixture follow-up remains within the existing job. The returned assignment
is resolved; no unit certification or new acceptance is inferred.

## For the next seat
### Task
Finish the fixture follow-up named by the job [ap:JOB]; stop rather than widen it.
### Purpose
Keep the fixture behavior reproducible without repeating completed work.
### Materials
Read [ap:JOB] and the previous Result [ap:RETURNED].
### Known
The loader exists. This leg covers only its named follow-up.
### Readings
The Conductor's assignment is not a change to the job's acceptance.
### May change
Only the job's granted files and this socket; follow its targeted test plan.
### Bring back
Write this leg's Result here, with its evidence and remaining work.

## If it happens again
Carry the fixture lesson explicitly to this job.

## For the human
The loader is delivered. The next leg finishes its fixture follow-up; acceptance
of the whole job remains with its existing owner.

## Run
```yaml
run:
  schema_version: 1
  id: "return-17"
  program: "[ap:PROG]"
  scope: "[ap:PROG]"
  producer: {kind: conductor, session: "cc-copied-conductor-id", conductor_number: 3}
  returned:
    - {socket: "[ap:RETURNED]", version: "rev 1", disposition: resolved}
  state:
    set: {next_step: "Collect this fixture follow-up."}
    memory:
      threads:
        fixture:
          scope: "[ap:PROG]"
          fact: "The fixture loader is delivered."
          next: "Keep the follow-up on the same fixture."
          source: "[ap:RETURNED]"
          leaves: "When the fixture follow-up is resolved."
      rules: {}
      owed: {}
    closes: []
    retires: []
  next:
    mode: self
    form: quick
    carry: {threads: [fixture], rules: [], owed: []}
  start:
    command: seat.quick
    argv: ["--agent", "quick-sol61-xhigh", "--socket", "$socket", "--program", "$program", "--row", "IMPL.primary", "--no-wait"]
  then: null
  on_return: null
  tidy: null
  card: {progress: "The fixture follow-up is next."}
```
````
<!-- return-example:end -->

Generic lesson: author the return and next job once; the structured projection
and explicit carry make that same decision executable, not a new decision.

### `run` field reference

Duplicate YAML keys and unknown envelope keys are malformed input.

| Field | Shape and meaning |
|---|---|
| `schema_version`, `id`, `program`, `scope` | Version `1`, stable opaque operation id, concrete program and scope handles. |
| `producer` | `{kind: conductor, session, conductor_number}`; a fork uses `kind: fork` and also names `base_session`. Provenance is not new authority. |
| `returned` | Ordered `{socket, version, disposition, observation?}` entries. Disposition is `resolved`, `partial`, `draft` or `unchanged`; only explicit `resolved` removes an unresolved full-program row. |
| `state.set` | Only changed owned fields, not a whole note, registry, policy, reading set, `in_flight`, `memory` or `log_head`. Full fields: `stage`, `active_scopes`, `last_decision`, `pending_halt`, `allocator`, `last_human_ruling`, `next_step`, `ledger_last`, `context`, `keep_writable`, existing `cost_so_far`. Quick fields: `state`, `result`, ordered `results`, `question`, `record`, `allocator` and corresponding next-step/handoff fields. |
| `state.memory` | Explicit keyed upserts in `threads`, `rules`, `owed`; each entry has `scope`, `fact`, `next`, `source`, `leaves`. Omission and empty mappings clear nothing. Typed on commit: an `owed` entry that opens or changes becomes a `prog_ledger_items` obligation (`item_kind: obligation`; a removed one is discharged), and each `run.returned` record becomes a `prog_bookkeeping_rows` row. Both ride ONE `RowsStore.commit_batch` under the per-key basis versions the journal saved before it ran — a stale version is `ProgConflict` and rolls the whole batch back, events included — and a crash between the commit and the journal save replays the same desired fields, never a second write. That batch never touches the W4-D `prog_conductor_*` tables. |
| `state.closes` | `{id, source}` entries for threads the Conductor says closed. |
| `state.retires` | `{class: rules \| owed, id, reason, source}` entries; the script never infers fulfillment or withdrawal. |
| `next` | One descriptor, or ordered descriptors with unique `key`s for an already-decided fan-out. At most one may be `self`. |
| `start` | Null, one `{command, argv}`, or ordered `{job, command, argv}` entries naming fan-out keys. |
| `then`, `on_return` | Null or JSON-compatible mappings. Unadopted: stored unchanged and not executed. Adopted: `then` is checked at preflight against the return loop's grammar and armed with the waits ([conductor-return-loop.md](conductor-return-loop.md)); `on_return` stays opaque data for the fork slot. |
| `tidy` | Null or the reviewed inventory/keep/retire selection below. |
| `card` | `{progress: "The Conductor's estimate."}` through the existing card owner. |

`next.mode` is `self`, `create`, `none` or `existing`; jobs use `form: full | quick`.
`create` requires `parent`, `title`, `node_type: ordinary | dock` and `tags`
(a list, never embedded in the title). A full create has the one complete
`dispatch` in `next.dispatch`. A quick create takes its prompt from *For the next
seat*. A fan-out uses matching `### Job · KEY` subsections there.
`create` may carry `record_kind` (a word from `config/record_kinds.toml`) in an older recipe; it is companion-authored data only and is never forwarded to NEXUS, which refuses the argument.

Every descriptor may supply `carry: {threads: [id, ...], rules: [...], owed: [...]}`.
Ids must be live after this page's requested updates and retirements. Omitted or
empty carry supplies nothing: no scope or audience default. Rendered
`### Carried memory` entries are `id · fact · next · source · leaves`, in class
order and then the supplied list order. Self mode replaces one owned block
between `<!-- conductor-carry:start -->` and `<!-- conductor-carry:end -->`.

### Existing next sockets

`next.mode: existing` adopts exactly one pre-made socket or dock named by
`handle`, which already holds its whole prompt or dispatch, such as a split
audit's adjudicator socket written before its finder started. The step reads that
socket's own assignment and runs the normal preflight and input derivation on
it; `$socket` is that node. It creates no second socket, rewrites no note, copies
nothing from the return page into it and adds no source handle for a blinded
reader. `carry` is refused here: its prompt already holds what it reads.
Registration, start, id, receipts and the wait are the same steps as for any job,
and it works inside an ordered fan-out too. This is an invented form
illustration, not a record:

<!-- existing-example:start -->
```yaml
next:
  mode: existing
  handle: "[ap:ADJUDICATION]"
  form: quick
start:
  command: seat.quick
  argv: ["--agent", "quick-opus55-max", "--socket", "$socket", "--program", "$program", "--no-wait"]
```
<!-- existing-example:end -->

An ordinary permitted reader receives the source-page reference to *For the next
seat*; that page is an additional step input only if the whole page is permitted.
A blinded reader receives only the supplied neutral briefing and explicit carry,
with no mixed source handle, return sections or snapshot in its socket, inputs,
human child or receipt beneath it. The delivered dispatch keeps the authored
`reads_forbidden` list whole; only an entry naming the submitted page itself is
left out, because the socket never cites that page. The source receipt stays
beneath the submitted page. The script is not a prose sanitizer.

The required input core is derived in Toolkit order, with pins and read depth
preserved. History barriers and accepted frontiers remain [ap:IABDLR]'s, and in
a full program preflight classifies history for every start, refusing it as
check 4 exactly as a full dispatch: a quick job is classified with its prompt's
column-0 `session_role:` line as its role (its reading set stays in its prose),
a `next.mode: none` relay resume with none, while a quick program's job carries
`derived: null` with its reason. Preflight checks mechanically decidable
DISPATCH SCHEMA lines 0–15, including a `prompt_for` as its target dispatch, and
names the failing check. Blindness, authority, conditional prose duties and the
assignment itself stay the Conductor's judgment. There is no new attestation
checklist.

### Starts and effect order

The six `start.command` values are `seat.dispatch`, `seat.quick`, `seat.fork`,
`seat.resume`, `relay.start`, `relay.resume`. `argv` excludes those command words
and is parsed by the existing seat or relay parser. `$socket`, `$program` and
`$page` are whole-token substitutions only. Seat starts use `--no-wait`.
`seat.fork` names an existing worker/pre-pass base, never Conductor `--self`.
The short grammar contains no shell evaluation, arbitrary command, pipeline,
environment assignment, cancellation, `--force`, fallback cast or service action.
It does not restrict the Conductor's existing authority outside this command.

After read-only preflight: publish input/receipt; adopt or create sockets; write
all assignment rows before any start; copy/read back/freeze the log before
removing or replacing prior content; project the human account; invoke the exact
starts; record native ids; write the card and check records; record handled-at
and state bytes; then wait. A fresh write-ahead row is `starting` with a null id;
a resume retains its id. `running` means accepted first input, not just creation.
PARTIAL remains unresolved; consolidation DRAFT remains in flight.

A fan-out starts in authored order, with per-job receipts. Wait observers run
concurrently and return the first actionable outcome, retaining exact re-arms for
the rest. They cancel or replace no worker. In an adopted program the
Switchboard holds every target's watch instead; the first completion leaves the
others open. A card/parse failure after start keeps
the worker id and its wait; resume at the failed effect, not at start.

## Memory, tidy and the frozen log

Now is the existing control fields; open-thread memory, standing rules and owed
items are the three `memory` classes. Record lives on its source page. The
Conductor classifies and decides closures; the engine only carries its selections.

At 40,000 UTF-8 bytes of live state and at every hand-over, print the complete
inventory, including exact unclassified legacy content. This is advisory, not a
cap, automatic trim, threshold warning or refusal. Copy the printed
`inventory` digests into `tidy.inventory`. Inventory ids include their class,
such as `threads:fixture`, `rules:launch` or `legacy:old_field`; `carry` ids do not
include that class prefix.

`tidy.keep` lists reviewed ids; `tidy.retire` entries have `{id, reason, source}`.
At hand-over every reviewed entry is accounted for. A preview can show the
inventory before a selection is complete; execution uses the completed selection.
New or changed items outside that exact reviewed inventory stay live and are
named as unreviewed arrivals. Legacy material is not retired by age or size.

Retirements and replacements have a new `Conductor log · ‹operation id›` AP with
`conductor_log: {schema_version: 1, program, operation, previous, source,
state_version_before, recorded_at}`. Copy exact prior content and source, read
back and freeze before removal; `log_head` links the new page. Never append to or
rewrite an old frozen log. Preserve older history pointers, current schema keys,
unresolved rows and unknown fields not explicitly retired. Each targeted state
search/replace must acknowledge one matched, applied edit and the intended
readback; version, updated and the full-state title follow acknowledged updates.
A step's state phase sends its field edits as one batched `note_edits` write,
where each edit still acknowledges its own matched, applied result and the
readback proves every field together.

Full programs use the sole canonical ConductorState pointer; quick programs use
their existing `quick_state` window. The quick adapter preserves primary/support
rows, active socket, worker sessions and ordered results, adds versioning on its
first scripted update, and does not add full fixtures, audits or consolidations.

## The small hand-over file

The file is UTF-8 YAML, one `handoff_request` mapping. It is not a root-note dump,
reading set or manually chosen successor session. Supply the facts only this session
knows; the command derives the state and measurements.

This is an invented form illustration, not a record, starting point or default
tidy selection. The empty inventory below is valid only when the live preview
really has no entries.

<!-- handoff-example:start -->
```yaml
handoff_request:
  schema_version: 1
  id: "handoff-003"
  session_number: 3
  occasion: handoff
  successor: {model: "anthropic/claude-opus-5-5", variant: xhigh}
  reason: "Context target reached."
  stopped_at: "[ap:LAST] · The fixture return was recorded."
  next_step: "Collect the existing follow-up, then read its Result."
  next_reads: ["[ap:ACT]"]
  waits:
    - {kind: seat, target: "cc-copied-worker-id", socket: "[ap:PAGE]", expected: "The follow-up will return."}
  unhandled_returns: []
  chat_only_notes: []
  tidy: {inventory: {}, keep: [], retire: []}
  report:
    summary: "The loader landed; its follow-up remains."
    observed_state: in_progress
    deliverables: []
    evidence: ["[ap:RETURNED]"]
    direct_worker_steers: []
    allocator_lines: []
    human: "The loader is delivered. The follow-up is still running; no acceptance is claimed."
  tethers: []
  development_artifacts: []
  card: {progress: "The fixture follow-up remains."}
```
<!-- handoff-example:end -->

Generic lesson: the session supplies facts and reviewed choices once; the same
file's dry run and execution use the same planner and existing launch owner.

`occasion` is `handoff`, `halt`, `work_complete` or `seal`; only `handoff` seats a
successor. Other occasions report an already-decided stop, not certification or
creation of a Program Seal. `report.observed_state` is `in_progress`, `blocked`
or `work_complete`. Terminal stops also require `card.result` and `card.owed`;
a done stop requires exactly one of `card.report` and `card.no_report`.
Context hand-over writes only the supplied Progress. The optional `successor`
mapping (`model`, `variant` or both; `handoff` only) passes the allocator's
Conductor seat to the self-resume dry run and launch as `--model`/`--variant` and
is recorded in the preview, run receipt and baton; without it the successor
inherits its predecessor's model and level.

Optional lists:

- `next_reads`: resolvable act-page hints, not a reading set or a Manager session
  page/to-do list.
- `waits`: `{kind: seat | relay, target, socket?, expected}` with actual copied ids.
- `unhandled_returns`: known return observations, or entries carrying an
  `observation` mapping; retain original episode ids and clocks.
- `chat_only_notes`: exact `text` or `fact`, `speaker`, `time` (or `at`), and
  authored class where needed; capture at Working notes before the baton cites it.
- `tethers`: `{handle, line}`, only the receipts the Conductor says are owed.
- `development_artifacts`: `{root, needs, release}` with literal absolute paths;
  `release` is exactly `at seal`, `keep`, `YYYY-MM-DD`, or `handed on to [ap:CORE]`;
  unreadable releases stay kept. Preserve other workers' list entries.
- Report `deliverables`, `evidence`, `direct_worker_steers`, `allocator_lines`:
  the existing account's supplied lists, not an inferred work summary.

### Preview, execute and recover

```bash
bash scripts/oc.sh handoff "[ap:PROG]" --file /absolute/request.yaml --dry-run
bash scripts/oc.sh handoff "[ap:PROG]" --file /absolute/request.yaml
```

Preview prints a concise summary of resolved identities, projected state sizes,
tidy counts (plus any unreviewed inventory hashes), planned page sizes, links,
card fields, self-resume preflight status and ordered effects; pass `--json`
for the complete structured plan.
It creates no throwaway session or persistent operation state.

Execution exports; logs/freezes before tidy; writes and reads back the baton;
checks records; files the account and registry link; links HTML; freezes; invokes
existing self-resume for a hand-over only; records the established successor in
live state/receipt; and calls the card owner. It preserves pending HALTs and
unresolved rows. A halt pins state, unresolved sockets, named halt record/human
handles and carried writable targets; other required pins remain the existing
halt duty.

For a done stop, start and collect the HTML writer under [ap:GHP6FU] §0 first, or
supply the explicit no-report reason and any report still owed. With
`card.report`, **after the new human child exists and before its freeze**, the
command runs existing idempotent `oc.sh html land REPORT --human NEW_CHILD` and
retains its link receipt. It starts no writer and invents no waiver.

There is one Report per numbered session, with actual author, evidence and
delivery/acceptance distinctions. Same-session continuation unfreezes its owned
Report, appends a dated entry and a new human child, and refreezes; another session
does not rewrite it. Its Continuation points to live state. The actual successor
id is written there and in the run receipt, not back into frozen prose.

The launch owner retains registry admission, inheritance, exact ignition, title
and binding verification and predecessor archival. Optional generated
`--handoff-facts-file` JSON appends one factual `Handoff facts` block after the
fixed ignition and before `digest.attach`, in that same first message. Omission
preserves the old ignition bytes. Facts say to read state live; they are not a
reading set, extra startup prompt, authority or acceptance.

A **nonzero** self-resume exit is not proof of no successor: creation, ignition
or binding may already have happened. Reconcile its last completed phase, ids,
first-send/binding evidence, live host/session and registry. Adopt or finish the
proved successor, including unfinished predecessor archival; never replace it,
retry blindly, use `--force` or paste into a fresh session while it is doubtful.
The universal manual resume sentence is printed only after absence of any created
successor is established.

One case is proved rather than doubtful: a Claude start the launch owner's own
`dead_before_input` rule excuses — its process exited, its owner is gone, no input
was ever accepted and nothing is pending — is no successor to adopt and no
creation absence. The seat step seats a fresh successor in its place and retains
the dead ids on the receipt. Every start the rule cannot excuse keeps the existing
reconciliation path; a later proven death can be retried by the same operation,
without a new retry limit.

## Receipts and interruption

Operation identity is program UUID, instruction UUID (or hand-over session number)
and authored `id`. After preflight the exact resume input and digest are retained under:

```text
~/.local/state/opencode-companion/conductor-bookkeeping/PROGRAM_CORE/OPERATION_KEY/
    input.json
    journal.json
    process.log
```

The key is a digest, not a title or timestamp guess. One citable `conductor_run`
receipt AP is beneath the submitted return page, or beneath live state/the quick
root for hand-over. It records operation, source, input digest, journal path,
ordered steps/effects, outcome and the exact next unfinished act. It never claims
an unacknowledged AP was published. This is evidence, not a second registry.
Edit witnesses in the Workflowy receipt carry SHA-256 digests and UTF-8 byte
counts instead of raw `before` / `after` text, including each field in a batch.
The local `journal.json` retains the full witnesses verbatim for recovery and
inspection; receipt publication neither rewrites nor prunes that evidence.
Only a completed pass's final receipt, read back equal to `journal.summary()`,
freezes; stale text stays writable and is logged. An unfinished pass can update
its owned receipt through unfreeze/edit/refreeze. The return page and its human
child stay writable.

Repeat the same command/id to resume the same receipt; completed effects do not
run again. After final publication, `input.json` is atomically cut to identity:
kind, program, root ids, page and resolved instruction id, operation id, input
digest and the exact submitted text. The program tree and other context are
removed. A finished repeat reads and prints its stored final `journal.json`
receipt before constructing an `OperationJournal`, loading input or publishing
anything to Workflowy. Identity-only inputs cannot be executed.
An unfinished operation keeps its full submitted snapshot, so a later
worker-filled page is recovered without overwriting it with the old prompt.
A genuinely new continuation uses a new id.
Unknown capture/send/start outcomes retain their invocation keys and evidence;
reconcile, do not allocate replacements. A program mutation section ends before
the long wait; a duplicate active invocation joins its operation rather than
competing with it. No lease, heartbeat or new waiter service is introduced. A
resume is proved only by a stamped input newer than the prior-input witness
recorded with its intent; an unread witness leaves the start unknown.

### Working store retention

`step --pack` is the daily pass, including its first activation run; it opens no
Workflowy connection. It cuts finished inputs left whole by an interruption or
older code, and packs operation folders 14 days after their final receipt.
An unfinished operation of a sealed program is cut and marked `abandoned`,
with its 14 days counted from the seal. Unsealed unfinished inputs stay whole.
An unreadable seal ledger keeps those inputs and counts the holds, without
stopping finished operations from being cut or packed.

The pass takes each program's `pack.lock` and tries each operation's existing
`execution.lock` without waiting; a locked operation stays for the next run.
It extends one `ManagerLibrary/conductor-bookkeeping/PROGRAM_CORE/YYYY-MM.tar.gz`
per program and finish month, atomically publishes it and reads every member back
before removing a source folder. Existing monthly originals remain in that file.
Old completed journals without a finish clock use their last persisted
modification time, recorded before the cut.

History's `prune` calls the same pack after all of a program's conversations are
observed trimmed, allowing an earlier pack. `returns.jsonl` stays byte-identical
through ordinary cuts and daily packs, and stays whole while the program is
unsealed. At a sealed program's trim it goes into the Library with the last
operations; a skipped locked operation keeps it until a later trim pass.

`oc-census.service` runs `step --pack` before the census, under its own timeout
of 1800 seconds with failure ignored. The daily pass atomically writes
`conductor-bookkeeping/pack-status.json` with UTC `at`, `ok`, `cut`, `packed`,
`abandoned`, `held_unreadable_seal`, `skipped_locked` and `error`; the census's
`bookkeeping:cut` line reads it. A filtered History pack does not refresh this
daily record. `--dry-run` reports the same decisions without writing or removing
anything. New unit installation remains the Manager's activation step; no
service restart is needed. Contract and fixture evidence: [ap:H8ECGZ].

## Return observations and size measurements

Both commands print `Return observations: ABSOLUTE_PATH` for the program's
append-only projection:

```text
~/.local/state/opencode-companion/conductor-bookkeeping/PROGRAM_CORE/returns.jsonl
```

Each full JSONL record has canonical `program`, stable `return_id`, established
`returned_at`, `kind` and actual target (`target_session`, or relay `series`).
Kinds are `seat`, `relay`, `in_series_piece_check`; a title containing “series”
is no proof of relay membership. `handler` is `Conductor`, `fork` or `script`,
with actual `base_session`, fork identity and native `input_id` or exact ledger
call ids when known. A script-only interface record has no paid-call identities.

Repeated waits/updates retain one episode id and its first established completion
clock. A new accepted follow-up's completion has another generation. Hand-over
flushes carried events into the same file without counting another return.
Still running, unknown status, timers and successor launch create no episode.
`handled_at` is written after handling/card/parse and before the next wait; an
unhandled episode omits it and remains right censored. Missing paid-call joins
are absent with coverage limits, not measured zero.

Pass this absolute projection to the unchanged measurement consumer
`baseline.py --return-receipts ABSOLUTE_PATH`, using [ap:VHB588]'s method. Retain
its coverage, unmatched call ids and before/after bundle. Keep relay-series and
ordinary returns separate; fewer paid wakes and fewer actual returns are not
the same claim, and fixture call counts prove no subscription saving.

The existing ledger phase owner recognizes a non-dry-run `oc.sh handoff` or
`oc_handoff.py` as its self-resume closing marker: wrap-up starts at that call;
post-handoff starts after that turn ends. The existing dry-run exclusion remains.
The measuring consumer, weights and episode classifier are not changed.

The hand-over receipt, preview and Report include `sizes.state` with handle,
basis, `bytes_before_tidy`, `bytes_after_tidy`, `after_basis: actual | projected`,
and `open_unit_prefixes` entries with unit, latest accepted PREFIX, bytes and
basis. Full state is exact note UTF-8, without title/tool framing; quick state is
its exact source window, excluding registry/policy. PREFIX bytes sum its own
note subtree, including detail children, not cited history. No accepted PREFIX
means null handle/bytes, not zero. Missing data is null with its reason.

After `step` edits/readback, receipt and incoming handling observations share
`state_handle`, `state_bytes_after`, `state_bytes_basis`,
`state_bytes_measured_at`. Hand-over's actual after count is the prepared baton
before later successor writes; preview counts are projected. Sizes are measuring
only, not a threshold stop, warning or reason for an extra model call.

Projection publication failure is surfaced with its exact pending write but
does not gate an otherwise valid execution or wake another Conductor. An
unfinished resume repairs that same observation through the existing append
owner. A finished repeat replays its recorded coverage unchanged; its journal
keeps the durable pending episodes, and the hand-over reader reports a torn
projection's limits. Until repaired, complete coverage and any saving are
unproved. Retain the projection through the after bundle and final report.
