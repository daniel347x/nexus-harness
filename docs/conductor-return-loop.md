# The Conductor's return loop

In a program that has adopted it, the Switchboard owns every wait the Conductor's
bookkeeping starts, and each return has one handler. If the Conductor already
wrote what a plain outcome means, a script carries out that instruction (lane 1).
Otherwise the current Conductor gets the return, with the information queued for
it since its last message (lane 2). The fork slot (lane 3) sits between them and
holds the fork lane ([conductor-forks.md](conductor-forks.md)); with
`conductor_fork: off`, or a return the fork lane does not take, lane 2 takes it.

A rule executes a judgment the Conductor already made. It matches fixed evidence
and runs the exact action that was armed; it never reads free prose, writes a new
assignment, chooses a model, accepts work or infers acceptance from exit zero, a
title or empty halt flags.

The Toolkit owns judgment and routing: When a worker returns [ap:IFLO88],
Starting workers [ap:X87LXF], the side channel [ap:RIXJ62] and, for relay
series, RELAY SERIES [ap:24ZVP5]. This file is the operator form and recovery
reference, not a routing authority. The return page and `oc.sh step` are in
[conductor-bookkeeping.md](conductor-bookkeeping.md); the engine's Switchboard in
[REFERENCE.md](REFERENCE.md), *Program Core and the Switchboard*. Design record:
[ap:YTGG90].

## When it applies

A program has adopted the return loop when both hold:

1. Its own policy, set by its own DECISION, says `return_loop: adopted`. The field
   is read where the `conductor_fork` dial lives: a quick program's policy, else
   the root note's `policy:`, else the StageConfiguration its ConductorState names.
2. The Switchboard has it in stage 2: `oc.sh switchboard on --program "[ap:PROG]" --why-file F`.

Read both halves of the switch with
`bash scripts/oc.sh switchboard return-status --program "[ap:PROG]" --json`: its
`switch` field is `{off, opted_in, why, by, live, stage}`, `stage` 2 when the
program is opted in and the Switchboard is on, else 1. The switch alone never
adopts, and neither does the field alone. A missing or unreadable field, an
unknown switch or a failed read is simply not adopted, with no refusal and no
warning. Installing the code adopts no program; nothing writes the policy field
but the program's own DECISION.

An unadopted program is unchanged: `then` and `on_return` are stored as given and
not executed, and `oc.sh step` keeps the caller-owned background wait
([conductor-bookkeeping.md](conductor-bookkeeping.md)). The quiet note works for
every program, adopted or not (*The queue*, below); the question digest applies
to an adopted program's Conductor.

## Commands

```text
oc.sh step PAGE [--max SECONDS] [--dry-run] [--json]
oc.sh switchboard return-status [--program PROGRAM] [--json]
oc.sh switchboard return-arm --file ABSOLUTE_JSON_PATH [--json]
oc.sh switchboard note --program PROGRAM --id ID --file ABSOLUTE_JSON_PATH [--json]
oc.sh switchboard return-message --file ABSOLUTE_JSON_PATH
oc.sh switchboard return-message-receipt --file ABSOLUTE_JSON_PATH
oc.sh switchboard return-action --id ACTION_ID
oc.sh steer "[ap:PROG]" --note --note-id ID --file NOTE.md
```

- `return-status` is read only: the program's return watches with their arms,
  episodes and scheduled items, the return actions, pending once keys, queued
  lines, due items, the observation projection's unpublished values and named
  gaps, and `switch`. `--program` filters actions and pending keys as well as
  watches and queued lines, before their display windows.
- `return-arm` is what `oc.sh step` calls for an adopted program; the Conductor
  does not author its request. Exit 0 armed (or an identical arming adopted),
  2 malformed or conflicting input with nothing written. Any other exit is not
  custody, and the step keeps its own waits.
- `note`, `return-message` and `return-message-receipt` exit 0 acknowledged (or
  an identical earlier receipt), 2 malformed or conflicting with nothing written,
  3 incomplete or unknown (the receipt names what exists, and the same request
  reconciles it), 4 a definite refusal. The two message verbs print JSON and send
  nothing. Outside scripts reach these verbs as child processes, never the store.
- `return-action` is the detached action child. It reads only its own stored
  action: argv carries no command, job or override.
- `status`, `commit`, `confirm`, `cancel`, `resume`, `on` and `off` keep their
  meaning.

## The adopted step

Run the one bookkeeping call in the **foreground** with a covering shell timeout:
`bash scripts/oc.sh step "[ap:PAGE]" --max 3000` for a seat, `--max 6900` for a
relay (Claude Bash: no `run_in_background`, `timeout: 600000`). After the starts
and their native ids are recorded, the step submits every target to `return-arm`
with the same `then`, `on_return` and bounds, and returns once the Switchboard
acknowledges custody of every target. The receipt says `Wait owner: Switchboard`;
`--json` lists the watch ids under `waits.watches`. No completion has been
observed yet. Run no second observer on the same target for reassurance.

If custody is not acknowledged for every target, the receipt keeps
`Wait owner: caller` and records `arming_failure` (its `reason`, and `missing`
for the unacknowledged targets), and the same call carries on with the bounded
caller-owned waits of the unadopted path, each with its exact re-arm command.
Nothing is started again. A foreground timeout shorter than the bound ends only
that observation: the workers keep running, and the same command run in the
background resumes the same operation.

For an adopted program the step validates `then` with the grammar below at
preflight; a malformed rule refuses the step (exit 2) before any effect.

## The `then` grammar

```text
then:
  schema_version: 1
  waits: [{key, target, max_s?}]        # explicit still-running targets, consumed from an earlier fan-out
  rules:                                # ordered: the first match wins
    - id: "a stable id, unique here"
      after: job:KEY | wait:KEY | rule:ID | {at: "ISO-8601 instant with an explicit offset"}
      when: {source: SOURCE, equals: VALUE}
      action: {kind: KIND, …}
```

`after` names what the rule waits on: `job:KEY`, a job this operation starts
(`job:main` for the singular form); `wait:KEY`, an entry of `then.waits`;
`rule:ID`, the target an earlier rule's `start` or `page` produces; or
`{at: …}`, one scheduled instant. Every label must have its source in the same
request. A `waits` entry's `target` is `{kind: seat, session}`, `{kind: relay, series}`
or `{kind: socket, socket}`; an omitted `max_s` keeps 3000 seconds for a seat
and 6900 for a relay. The arming identity is the program, the step's operation
and the label: repeating the same request adopts the same watch and
commitments, and a changed request under the same identity is an input
conflict. The receipt lists the chosen rule and any other rule that matched.

A rule acts only on the return of the target its `after` names, and only on a
clean end: among the rules naming that target the first match wins, and an end
in attention or failure (a crash, an error result) matches none and reaches lane
2 with that reason. A `then.waits` entry is watched as a target of its own; a
`rule:ID` rule is armed on the worker its `start` started, or on each worker its
`page` started, once that start is established. A `start` fires only from its
matched rule, never from a bare turn end.

| `when.source` | `equals` |
|---|---|
| `note_last_line` | One exact string: the last nonempty line of the current output note, outside fences and the preserved prompt. |
| `native_last_line` | One exact string: the last line of the awaited input's own final reply (Claude's result, OpenCode's assistant text after the input, Antigravity's committed reply), never a prompt. |
| `gate_record` | A nonempty mapping of exact typed equalities on `artifact`, `target`, `target_version`, `baseline_version`, `verdict`, `above_bar`, `below_bar`, `confidence`, `halt_flags`, `findings`, `work_order`, `ledger_items`, with `record: {target, target_version}` selecting the current record. Missing and null differ; an empty list matches only an empty list. |
| `wait` | `still running`; its only action is `rearm`. |
| `clock` | `due`, with `after: {at: …}`. |

Evidence that cannot be tied to the awaited episode (several eligible records, an
unreadable block, a later Continuation, a PARTIAL, a missing field) is
unavailable: the rule cannot run, and lane 2 names the missing witness.

| `action.kind` | Effect |
|---|---|
| `none` | Records the outcome and queues its pointer; no start and no DECISION. |
| `rearm` | Keeps the same watch and bound; no new observer and no paid wake. |
| `wake` | Lane 2 at once, with the outcome; it bypasses the fork slot. |
| `page` | `page: "[ap:PAGE]"`: an already-authored return page, planned at arming (its own operation id `run.id`, input digest and jobs stored), whose whole `oc.sh step` runs once, detached, under that identity (a PAGE). Its start rows and P9 labels are its own jobs', never the arming page's. |
| `start` | `socket` and `start: {command, argv}`: an already-written job, compiled into one Switchboard commitment and started through the engine's `actions.start_seat` (a COMMITMENT). |

A `start.command` is `seat.dispatch`, `seat.quick`, `seat.fork` (an existing
seat or pre-pass base) or `seat.resume` (an explicit session), parsed by the real
seat parser; a relay start, or anything that needs a return page's effects, is a
`page`. Whole tokens only: `$socket` (the action's own socket), `$program`,
`$page`, and `$event_session`, which may stand only as `seat.fork`'s `--base`
value and is bound at arming to the session of the job its `after` names: the
returning pre-pass's id. No shell text, `--self`,
`--fork-self` or `--force`. An existing `--then-start` commitment on the same
socket, with the same program, after-session and command, is joined; a
conflicting one cannot run and wakes the Conductor.

**PAGE and COMMITMENT are different forms, never two ways of making one start.**
A PAGE runs the stored return page's whole operation once, with its receipts,
state, human child and card; each of its jobs claims its socket (one live
commitment per target) before it starts and is counted by the engine's automatic
start counter. A COMMITMENT is one `actions.start_seat` call under its commitment
identity. It writes no ConductorState: the engine's records, the action receipt
and the queued line name the start, and the Conductor records it through its own
next page.

## The five ordinary uses

Each example is an invented illustration, not a record or a default; the
handles, lines and agents are made up.

A bounded observation that says the worker is still running keeps the same watch,
with no completion and no paid re-arm:

<!-- use-still-running:start -->
```yaml
then:
  schema_version: 1
  waits: []
  rules:
    - id: "keep watching"
      after: "job:main"
      when: {source: wait, equals: "still running"}
      action: {kind: rearm}
```
<!-- use-still-running:end -->

A pre-pass whose fixed completion line matches starts the already-written seat
fork on its prepared socket, with the returning pre-pass as its base (never a
Conductor `fork --self`):

<!-- use-prepass-fork:start -->
```yaml
then:
  schema_version: 1
  rules:
    - id: "fork the prepared author"
      after: "job:prepass"
      when: {source: native_last_line, equals: "done [ap:PREPASS]"}
      action:
        kind: start
        socket: "[ap:AUTHOR]"
        start:
          command: seat.fork
          argv: ["--base", "$event_session", "--socket", "$socket", "--no-wait"]
```
<!-- use-prepass-fork:end -->

A test analyst's or other support return that owes no gate is queued, with no
DECISION and no start; the primary's watch is untouched:

<!-- use-support-none:start -->
```yaml
then:
  schema_version: 1
  rules:
    - id: "record the analysis"
      after: "job:analyst"
      when: {source: note_last_line, equals: "ANALYSIS · done"}
      action: {kind: none}
```
<!-- use-support-none:end -->

A clean return starts an already-written next job. Here a finder lands and an
already-authored page starts the adjudicator on its pre-made audit dock through
`next.mode: existing` ([conductor-bookkeeping.md](conductor-bookkeeping.md),
*Existing next sockets*); an ordinary prepared job would be a `start` instead:

<!-- use-written-next-job:start -->
```yaml
then:
  schema_version: 1
  rules:
    - id: "start the adjudicator"
      after: "job:finder"
      when: {source: native_last_line, equals: "done [ap:FINDINGS]"}
      action: {kind: page, page: "[ap:ADJPAGE]"}
```
<!-- use-written-next-job:end -->

An off-peak start waits on its scheduled item, not on a Conductor timer:

<!-- use-clock-start:start -->
```yaml
then:
  schema_version: 1
  rules:
    - id: "start off-peak"
      after: {at: "2026-12-07T06:00:00Z"}
      when: {source: clock, equals: due}
      action:
        kind: start
        socket: "[ap:NIGHTJOB]"
        start:
          command: seat.quick
          argv: ["--agent", "quick-sol61-xhigh", "--socket", "$socket", "--program", "$program", "--no-wait"]
```
<!-- use-clock-start:end -->

An unrecognized result goes to lane 2.

## Lane 2 and the current address

A program's returns belong to the address `conductor:[ap:P]`, resolved at the
moment of delivery by Program Core's qualified answer: the newest registry row
bound to a session, and only when that session is live. One outcome-first notice
goes through the engine's Door: the return id, target and output with its report
status and heading, the source page and rule (or no rule matched, with why), the
fixed fields read, the ids already started, unresolved work (each prepared
alternative still armed, with its cancel command, and the operation's targets still
running) and the step's receipt. Returns that become actionable before one notice
is admitted ride it together, each by id.

- **UNKNOWN** (a source that cannot be read) is held on the watch: never a death,
  never a resend.
- **Proved gone, or a sealed program:** the notice is kept as a held line for the
  successor's first message, and the Manager hears through the engine's
  `conductor_gone` route. No successor and no fork is started.
- **A new Conductor between observation and delivery:** the address is resolved
  again at the send; the waits and queued lines belong to the new Conductor.

A held notice rests while no qualified current recipient is indexed, or while
the program is off. When that condition clears, the same routing action resumes;
no child is respawned on each empty pass and no replacement notice is created.

## The queue: quiet notes and the question's digest

Every completed rule, fired action, commitment outcome, relay recovery pointer,
held notice and note pointer enters the engine's one digest with a deterministic
source key; a repeat of the same source returns the first line. Queued lines ride
the next message that reaches the Conductor, under `From the Switchboard, not Dan
· since you last looked:`: a Switchboard delivery, a program steer, a successor's
ignition or, in an adopted program, a question. They are taken only on a
delivered or pending receipt; a
refused or unknown send leaves them queued. `oc.sh switchboard status --program P`
and `return-status` list them meanwhile. There is no queue cap, age drain or
count-based wake.

**A quiet note** is a record that needs no answer:
`oc.sh steer "[ap:PROG]" --note --note-id ID --file NOTE.md`. It is composed under
the caller's true label (never one the caller supplies), captured as one
`🗒️ Note · …` record in the program's 📁 Working notes (else its root), read
back, queued as one line `Recorded note from SENDER · [ap:NOTE] · no answer
requested.`, and frozen. Nothing is sent: no Send, steer, prompt, resume or ask.
A retry with the same `--note-id` adopts the record and its line. Exit 0 recorded
or adopted, 2 malformed, 3 incomplete (repeat the same command), 4 refused; a
failed publication is the sender's, never a wake of the Conductor. `--note` takes
the program root alone (no `--sid`, `--queue`, `--model` or `--variant`). A
ruling (`--rules`), Dan's words, the inbox's relay or a relayed question is never
quiet: it is set aside and sent at once as an ordinary steer, and the engine verb
refuses (exit 2) a request whose sender label or text claims Dan's words or a
ruling. In an adopted program the line is read at the next Switchboard delivery
or any other message. In an unadopted one, the Conductor's own background wait
ending is not a message and a question carries no queued lines: the line waits
for the next steer, delivery or ignition.

`--queue` is different: it is a real steer whose delivery waits out the target's
open turn; it is sent, and it can wake.

**In an adopted program a question carries the queued lines.** `oc.sh ask` to an
adopted program's current Conductor prepares the digest (`return-message`) immediately before the send,
after persisting its `attachment` in the ask ledger, so the lines ride inside the
same question input. After the native outcome it marks exactly that snapshot
taken under the native message key (`return-message-receipt`: `delivered` on
Claude and Antigravity, `pending` for OpenCode's queued delivery). There is no
second send and no shifted answer window; `--wait-on` repeats a lost receipt under
the same attachment. If preparation fails, the question goes unchanged, the lines
stay queued and the ledger records the gap. A question to an unadopted program's
Conductor, or to an ordinary worker, carries nothing and goes exactly as before:
no digest, no ledger `attachment`, no `⚠️` line.

## Relay targets and clock starts

A relay target's watch reads the series' own state in the keeper's pass (never
`relay wait` there). An active piece check or repair is running work, not a
return; only an exposed stop or a finished series is the return. A dead owner
gives one queued recovery line, and the relay is not started again. Delegated
piece checks: [relay.md](relay.md) and RELAY SERIES [ap:24ZVP5].

`after: {at: …}` stores one scheduled item, also on a page that starts no
worker (the item then holds custody alone). The engine's `return_clock` rule fires
it once on or after the instant (a past instant is due on the next pass; a
restart fires the same key once), through the same checks as any start of its
kind: the switch, a Manager's suspension, admission, the one-commitment-per-socket
guard and the cap. No Conductor timer, `oc_timer` or background sleep is
involved. A Manager's or Dan's steer after arming never hides the item: at the
instant it is suspended and the Conductor is woken once with its line (`confirm
N` or `cancel N` for a start, the page to step for a PAGE), as the engine's own
suspension wakes it; while `off`, the line is queued for its next message.
`oc.sh switchboard confirm` (or `resume` for a held one) then fires a suspended
start once, under the same scheduled key; a suspended PAGE is run by stepping its
page. An item that cannot start sends one lane-2 notice naming the failed check.
`off` keeps the item; `on` follows the engine's own semantics. A new date is a
new arrangement.

## The fork slot and the off path

At the no-rule boundary the return reaches the fork slot. With no provider
installed, every such return goes to lane 2, whatever the policy says. With
`conductor_fork: off` no provider is called, and the return goes to lane 2 with
`The fork lane is off.` An `on_return` hint never overrides `off`; an explicit
`wake` bypasses the slot. `off` is never an instruction to fork. The slot names
the fork lane (`engine.switchboard.conductor_forks:ForkLane`); what another dial
value, or an absent one, does at this boundary is the fork lane's:
[conductor-forks.md](conductor-forks.md).

## Warmth

While an adopted program's native Claude Conductor has armed watches, the owned
fork-base warmer holds its base with one `watch:ID` claim per watch
(`retain_wait`), on its own call clock, and releases each claim when its watch
closes. OpenCode Conductors are `not applicable: native Claude sender`. Detail:
[claude-headless-host.md](claude-headless-host.md), *Owned fork-base warmth*.

## Failures and recovery

| Situation | What happens |
|---|---|
| No rule matches | Lane 2 (or the fork slot), with the fixed evidence. No inferred next step. |
| A rule's evidence or action cannot run | Lane 2 names the failed source, check or effect and what was produced. Every other watch and commitment stays. |
| A COMMITMENT start is refused | Its failed check is recorded and lane 2 is woken once; no fallback start. |
| A start's outcome is unknown | Pending reconciliation with its exact ids; nothing is resent or relaunched to clear it. |
| An action child dies | The same action is reconciled from its process witness and the existing receipts; known starts are adopted, never replayed. |
| The keeper stops | Running workers and action children keep running; a restart reads the same watches and actions. The engine's own check tells the Manager. |
| A PAGE starts one fan-out job, then fails | The step's receipt keeps each established id; settlement resumes the same operation once, never repeating a known start, and a job still unproved after that goes to lane 2 once. |
| A Manager or Dan steer races a start | The engine's existing suspension and admission decide. A start (matched or scheduled) or a scheduled PAGE suspended at its firing wakes the Conductor once with its line (`confirm N` / `cancel N`, or the page to step), as the engine's own suspension does; while `off` the line is queued. An admitted effect is recorded, not undone. |
| `off` | Armed rows stay; nothing is started or woken by the loop: a return's PAGE or wake does not run, a matched start's commitment is suspended (`confirm` fires it once, `cancel` drops it), and the return's line is queued for the Conductor's next message. Switching on replays nothing. Real steers and questions go through. |
| The program not adopted, or in stage 1 | Not adopted: nothing is armed. Stage 1: a return watch keeps only its would-have record; nothing is routed, started or woken. |
| A quiet note's publication is incomplete | Exit 3: the same `--note-id` adopts the record and repairs the missing step. No wake, no duplicate. |
| The question's digest is unavailable | The question goes unchanged; the lines stay queued. |
| The observation projection fails | The pending value and its named gap stay (`return-status` `observations`); work and watches are untouched. |

## Observation coverage

Returns are projected into the program's `returns.jsonl`
([conductor-bookkeeping.md](conductor-bookkeeping.md), *Return observations*),
read by the unchanged measurement consumer. A script-only handling has
`handler: script` and no paid-call ids; lane 2's input id comes from the Door's
receipt. The loop projects kinds `seat` and `relay`; a relay series' owner projects
each delegated piece check as one `in_series_piece_check` return (the checker's done and
its mechanical application together, `handler: script`, the same id across restarts).
Still running, clock events,
warm pings, quiet notes, process exits and hand-overs create no return. Keep
relay-series returns and ordinary returns apart when measuring.

## What it does not do

The return loop itself launches no fork; the fork lane in its slot does
([conductor-forks.md](conductor-forks.md)). There is no second loop, daemon, queue or poller: the
engine's keeper, Switchboard, digest and Door do the work.
There is no second sender: warmth uses the existing owned fork-base warmer. There is no queue cap,
age limit, retry counter, confirmation or approval step. `off` is never an
instruction to fork. Installing it adopts no program and changes no program's
waits, cast or fork policy.

## Known limits

- **Warmth after a hand-over.** The wait claims move to a successor at the
  program's next `return-arm` or routed return; until then the successor is not
  yet held warm. A watch opened in the keeper's pass gets its claim the same way.
- **Clock rules of `none`, `wake` or `rearm`.** The grammar accepts them, and
  they are not scheduled; only `page` and `start` are.
