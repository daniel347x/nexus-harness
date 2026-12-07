# Conductor forks: the fork lane

In a program that has adopted the return loop, a return that no rule the
Conductor armed handles reaches the fork lane before it reaches the Conductor.
The lane may fork the Conductor: the fork holds the Conductor's conversation,
reads the return, judges it with the Conductor's authority and writes the one
return page; the engine runs that page. Every other program, and every return
the lane does not take, keeps the Conductor's own path.

Judgment lives in the Toolkit: 🍴 CONDUCTOR FORK [ap:KBE3LV] and When a worker
returns [ap:IFLO88]. This file is the operator reference. The return loop is
[conductor-return-loop.md](conductor-return-loop.md); the page and its command
are [conductor-bookkeeping.md](conductor-bookkeeping.md); diagrams:
[architecture/opc-fork-lane.md](architecture/opc-fork-lane.md). Design record:
[ap:1AJIEE].

## When it applies

Only in a program that has adopted the return loop (its own policy says
`return_loop: adopted` and the Switchboard has it in stage 2), decided by the
same rule as the rest of the loop (`conductor_return_rules.return_loop_adopted`).
Installing the code adopts no program and changes no `conductor_fork` value.

The dial is the policy's `conductor_fork`:

| Value | At a return no rule handles |
|---|---|
| `off`, or YAML `false` | No provider is called: lane 2, `The fork lane is off.` |
| `heavy` (absent, `on` and `true` read as heavy) | A fork when the Conductor's measured context is below 45% and the return is heavy; else lane 2 with the reason. |
| `all` | A fork for every return the lane may take. |

A return is heavy when at least one holds: the job's `on_return` hint says
`route: fork`; the output's subtree is 30,000 UTF-8 bytes or more; its current
record says blocked, contract or PARTIAL, or a verdict carries findings. A
`HANDOVER` act, a return with no established return id, and a scoped dial whose
selection the reader could not establish stay with the Conductor. On Claude and
on Antigravity, a blocked or contract outcome, or a hint counting a prior stop,
raises the fork one supported level above the Conductor's, never below `xhigh`
(at the highest supported level it keeps the Conductor's); otherwise the fork
keeps the Conductor's level. `fork_batch` (a positive integer, default 3) is the
number of settled fork pages queued before one batch wake.

## Commands

```text
oc.sh switchboard return-status --program PROGRAM [--json]
oc.sh switchboard return-action --id ACTION_ID
oc.sh switchboard return-fork-proof --id ACTION_ID --attempt N --candidate KEY [--json]
oc_seat.sh fork --return-action ACTION_ID [--no-wait]
oc_seat.sh fork --self --return "[ap:OUTPUT]" … [--note '…']
```

- `return-status` lists the program's `fork_return` actions with the other
  return actions, and the queued lines.
- `return-action` is the detached child that runs an action's chain; it reads
  only its own stored action.
- `return-fork-proof` binds one attempt's reserved candidate once (an identical
  repeat adopts): exit 0 bound, 2 malformed, 4 refused (another candidate or
  attempt, or a settled action), nothing changed.
- `fork --return-action` is the return door the chain calls. A base whose turn is
  open leaves the action pending (exit 2, no attempt spent); `Nothing started`
  is a refusal.
- `fork --self` is the Conductor's own call. In an adopted program, on returns
  the engine has just delivered to it, it joins the lane (below); otherwise it is
  the manual fork of 🍴 CONDUCTOR FORK.

## One handling action

The lane claims a return only after its `fork_return` action is durable, so a
failure before that leaves the return with lane 2. One action per program runs at
a time; the others wait behind it, durable, with no child running. The chain
advances one phase at a time in the detached child, and a waiting phase leaves
the action pending for the existing settler:

1. **Packet**: assembled once (below).
2. **Arm**: a candidate id and a one-use nonce reserved for the attempt, the arm
   written into the return watch's body, the proof bound (`ForkLane.proof`).
3. **Launch**: the return door forks the Conductor's live bound session with the
   proof. Claude: `oc_claude.start`'s `fork_return_proof`, the door's receipts
   keeping the candidate and first-send ids. Antigravity: `oc_agy.fork` of the
   idle base (no self-call binding), the door's receipts keeping the allocated id.
   OpenCode: `oc_manager_fork.start_conductor_return`. All three label the fork
   `fork_point: return` with its action, attempt, creation key and return ids, and send the
   same first message (`conductor_fork_return_prompt`).
4. **Running**: one bounded observation (540 seconds) at a time.
5. **Page**: the fork's last line names its page; the page must be this action's.
6. **Execute**: the page's one bookkeeping operation (`execute_step`), resumed
   once if it is not yet completed.
7. **Delta**: one queued line, key `fork:ID:delta`: the page, the operation, the
   decided clauses, the starts and the wake.
8. **Settle**: each return handled, with `handler: fork`, the fork and base
   sessions, and the fork's paid-call ids when the usage join was read.
9. **Wake** (below).

## The packet

The fork's first message is the stored packet between an identity paragraph (the
fork is the current Conductor for these returns) and the one work instruction:
judge the return, keep the authority, DECISION and Ledger duties, write the one
return page and stop, ending with `CONDUCTOR PAGE · [ap:PAGE]`; no nested fork,
start, registry rewrite, map refresh, self-resume or Manager question.

The packet (`conductor_loads.packet_material`, rendered with `chunk_text`) holds
each return's current Result, PARTIAL or Continuation — sliced at its boundary by
the shared landing reader, never the preserved instruction prompt — with its
report-detail children in source order, each under its own handle, revision and
source boundary (an action carrying one context per return reads them in that
order); the current ConductorState, identified by its inherited whole-copy
witness when the base's recorded inventory holds that exact version, else whole
with prior and current witnesses; the decisions queued
since the Conductor's last delivery (read, not taken); each context's previous
job's *For the next seat*; any changed, new or withdrawn standing source as an
identified complete replacement; and §6.8's act chunk with resident spans
subtracted. The base's inventory comes from the context's `base_inventory` or
from that base's earlier fork actions; its startup record is written by `oc.sh
conductor_loads summary PROGRAM --record`, run in the base's own turn (INIT's
minimal base). A base with neither gets a packet that says its inventory is
unrecorded: the baton
goes whole, standing sources go as references with their current witnesses, and
the chunk subtracts nothing. A required return or baton that cannot be obtained
hands the return to the current Conductor with the gap named, and the action
launches no apparently complete packet; a material failure that still yields the
whole baton keeps it and the focused self-fetch, with the reason named. The
packet witness and the inventory used are recorded on the action. A retry's
packet adds what each earlier attempt produced. Detail:
[conductor-loads.md](conductor-loads.md).

## The page and its control block

The page is the ordinary return page of
[conductor-bookkeeping.md](conductor-bookkeeping.md), with
`producer: {kind: fork, base_session: …}`, and inside `## Decided` one fenced
`conductor_fork_return` mapping:

```yaml
conductor_fork_return:
  schema_version: 1
  action: "‹action id›"
  attempt: 1
  returns: ["‹return id›"]
  wake: none          # none · halt · manager · dan · unit · wave
  question: null      # manager or dan only: {text, recommendation, evidence: [...]}
```

The engine checks it with the bookkeeping's own parser: the same action, attempt
and ordered returns, the producer a fork of this action's base, a known wake, and
a question only on a `manager` or `dan` wake. A page that fails is no page.

## Wakes

The Conductor is woken by the page's named wake, by the settled fork pages queued
for it reaching `fork_batch`, and by a return handed back. Otherwise each page's
delta line rides the Conductor's next message. Every wake goes through the
return loop's notice path and the Door; a wake that cannot be delivered is held,
and the action stays pending with its reason. A settled page's held wake does not
hold the program's next fork slot. An existing wake intent and native identity
remain owned until reconciled, even if another real wake takes the queued deltas
first; the same message is never resent under a new identity. A held batch with
no wake intent is no longer sent if another real delivery has already taken its
deltas.

## Failures and recovery

| Situation | What happens |
|---|---|
| The door refuses (`Nothing started`) | The return is handed back: one notice naming the returns, the attempts and the refusal. |
| Attempt 1 fails, or ends without a page | One automatic retry, its packet naming what attempt 1 produced. |
| A failed attempt had already landed its page | That page is found, validated and used; it is not judged again. |
| Attempt 2 fails | Handed back. No third attempt and no replacement fork. |
| The launch's outcome is unknown | `launch_unknown`: the id and owner are kept, one notice is queued, and only the door settles that same id. Nothing is relaunched. |
| A lost launch reply | The door's receipts keep the allocated id; a replay adopts the fork carrying the action and attempt. |
| The Conductor's turn is open | Pending; no attempt is spent. |
| The page is valid, its operation not completed after one resume | Handed back with the page kept and the operation's receipt named. |
| The action child dies | Its row is settled from its claim and receipts by the existing settler, never run blindly again. |
| The keeper stops | Forks and children keep running; a restart reads the same actions. |

A hand-back settles the returns as the Conductor's (`handler: Conductor`) and
frees the program's next queued action.

## The Conductor's own `fork --self`

In an adopted program, when the Conductor's current input carries returns lane 2
delivered, `fork --self` hands them to the program's handling action (joining an
action that already holds them) and launches attempt 1 itself with the engine's
packet once the action's turn comes. The transfer retains each delivered return's
output, original instruction and current policy, including `fork_batch`. The seat
script submits the transfer, status reads and launch receipts through the internal
`switchboard return-fork-manual --file` boundary; it never opens the engine store.
After launch the call returns without a second completion wait or base doorbell:
the engine settles the page, retries a definite failed attempt once through the
return door, and owns every named or batch wake. With nothing delivered, or in an
unadopted program, the manual fork and its caller-owned wait are unchanged.

## Adoption

No program uses the lane until it adopts the return loop by its own DECISION.
A first adoption of the minimal base is recorded by that program. `off`, wherever
set, stays off; installing or restarting changes no program's policy.

## Observations

Each handled return is projected into the program's `returns.jsonl` with
`handler: fork`, `fork_session`, `base_session` and the fork's paid-call ids, or a
named gap when the usage join was not read. Measure relay-series returns and
ordinary returns apart.
