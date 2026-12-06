# Proposed: session lifecycle for Claude Code, OpenCode and Neon

**Proposed, not built.** These diagrams belong to the design study [ap:E7O4O0] (rev 2) of the program
[ap:RE7EUZ]. They describe a direction, not the code. The current architecture is in the maintained diagrams
beside this folder: [opc-seat-lifecycle.md](../opc-seat-lifecycle.md), [opc-host-core.md](../opc-host-core.md),
[opc-claude-host-sessions.md](../opc-claude-host-sessions.md), [opc-neon-host.md](../opc-neon-host.md),
[opc-opencode-sessions.md](../opc-opencode-sessions.md), [opc-host-store.md](../opc-host-store.md),
[opc-program-core.md](../opc-program-core.md) and [opc-host-callers.md](../opc-host-callers.md). Nothing here
replaces them.

## 1. Four layers, and the ladder that releases a session

Running, idle, done and gone are facts on four different layers. Three things stay distinct on the first
layer. A turn is the runtime's own activity, started by an input or by the runtime itself (a wake). Work is
what is outstanding: a background task, a wake, a pending input. An episode is one accepted input through
its terminal witness. An episode can span several turns and waits: Neon keeps the prompt open across a
background task and its wake turn. It can also end before a wake turn runs, as on Claude Code.

A session leaves in three ordered steps: its process is closed (R1), its working records are forgotten (R2),
the space is reclaimed (R3). Closing a process deletes nothing: the next input resumes the conversation in a
new generation. A closed process and what the host still holds for it are two facts: live measurements found
the host still holding a closed Neon generation's output descriptors just after its processes were gone,
released within 30 seconds where the moment was sampled.

```mermaid
flowchart TD
    subgraph Turn["Turn and work"]
        Running["A turn in progress, started by an input<br/>or by the runtime itself: running"]
        Waiting["No turn in progress, something outstanding:<br/>background work, a wake, a pending input,<br/>or an open episode's terminal witness: waiting"]
        Idle["No turn in progress, nothing outstanding,<br/>work positively empty: idle"]
    end
    subgraph Episode["Episode, per accepted input"]
        EpOpen["Open: an input was accepted"]
        EpClosed["Closed, with its outcome, by its terminal witness:<br/>Claude's primary result, Neon's correlated ACP response,<br/>OpenCode's typed idle message"]
    end
    subgraph Obligation["Obligation, per job"]
        Done["Result attributed to the episode, delivery complete: done"]
    end
    subgraph Process["Process, per generation"]
        Alive["Process tree alive"]
        Closed["Closed: tree absent, lock free, conversation resumable"]
        Released["Released: the host holds no descriptor,<br/>task or object for that generation"]
    end
    subgraph Retention["Retention, per conversation"]
        Live["Working records live"]
        Captured["Captured in History, original verified"]
        Forgotten["Forgotten: tombstone only"]
        Space["Space reclaimed"]
    end
    Running --> Waiting
    Waiting -->|"a wake turn or a pending input starts"| Running
    Running --> Idle
    Waiting --> Idle
    Idle -->|"an input arrives and is pending"| Waiting
    Idle -->|"an input is admitted"| Running
    EpOpen --> EpClosed
    EpClosed --> Done
    Alive --> Closed
    Closed --> Released
    Idle -->|"R1: episode closed, settled for the class's grace, no hold,<br/>rechecked under the Send gate; safe only under the premise<br/>that a settled session starts no work by itself"| Closed
    Closed -->|"next input resumes: a new generation"| Running
    Live --> Captured
    Captured -->|"R2: History's trim plan; whoever depends on a record<br/>has taken its own copy first"| Forgotten
    Forgotten -->|"R3"| Space
```

## 2. One lifecycle card per session: one writer, one way to read

Each card has exactly one writer, and nobody else sets a session's state. For Claude Code and Neon the writer
is the Claude host, which owns the runtime's evidence and also performs the acts asked of it. For OpenCode
the two are different: the OpenCode service performs the acts, and Program Core's one reader writes the card
from what it observes. Everyone else asks for an act (close, send, forget, hold) with a typed decider, and
the card's writer records the result and who asked.

Everyone reads a card the same way, through one read interface with one call, one held change feed and one
format. The interface is a module in the caller's process, not a service. The cards live with their writers,
in two stores: Claude's and Neon's in the host's store, OpenCode's in the engine's store, because the Claude
host does not host OpenCode. The interface hides which store answers. No read of a card observes a runtime,
reconciles or writes.

One observer per runtime keeps the card current. For OpenCode that observer is a poller, Program Core's
existing reader, because the service offers no reliable event replay. It makes no call to the Claude host and
never waits behind one. A card whose writer is stalled or down shows its age and reads `unknown`, never a
stale `idle`. For OpenCode a caller that needs an answer now can make one fresh observation through the
writer's own code, which writes nothing. For Claude Code and Neon there is none: the owner is the stalled
loop, and nothing may observe in its place.

```mermaid
flowchart LR
    subgraph Writers["Each card has one writer. Nobody else writes it"]
        CW["Claude Code: the host's NativeSession.project,<br/>at protocol frames and process exit"]
        NW["Neon: the host's Runtime boundary handlers,<br/>at ACP frames, hooks and process exit<br/>(an owner-side observer only if a measurement finds a fact with no boundary)"]
        OW["OpenCode: Program Core's one reader observes the service<br/>on its own cadence, never behind a Claude-host call"]
    end
    subgraph Performers["Who performs an act asked of a runtime"]
        HostVerbs["The Claude host's verbs: close, send, forget, hold"]
        OCService["The OpenCode service: prompt, DELETE"]
    end
    Actors["Everyone else: the watch seat, a Manager by hand,<br/>a steer, History"] -->|"ask for an act, with a typed decider"| HostVerbs
    Actors -->|"ask for an act"| OCService
    HostVerbs -->|"the result and who asked"| CW
    HostVerbs -->|"the result and who asked"| NW
    OCService -->|"observed afterwards; the decider<br/>from History's own record"| OW
    CW --> HostStore["Host store: Claude and Neon cards, with versions"]
    NW --> HostStore
    OW --> EngineStore["Engine store: OpenCode cards<br/>(Meta's existing session row), with versions"]
    HostStore --> Reader["Reader processes: stored read and held change feed,<br/>off the host's core loop"]
    Reader --> Interface["ONE read interface, a module at the seat_turn seam:<br/>card(session) and changes(cursor), held;<br/>one format: identity, process, episode, work, holds,<br/>store identity, version, coverage and age"]
    EngineStore -->|"read-only, held on the store's change counter"| Interface
    Interface --> Waits["Waits: hold on a version"]
    Interface --> App["Manager App: held changes"]
    Interface --> Verdict["seat state and TurnEnd:<br/>one phase function of the card"]
    Interface --> Core["Program Core: the cross-runtime index<br/>of programs, sockets and legs"]
    Core --> Machine["State machine for programs and decisions:<br/>coarse session facts in, holds out"]
```

## 3. Who decides, who acts, who judges

The check and the close are code and need no agent. The runtime's owner closes its own process, because only
it holds the Send gate and can recheck at that instant. The gate excludes our inputs and holds, not work the
runtime starts by itself. Claude's close rests on its qualified envelope and a native readback. For Neon that
premise is unproved, and no automatic Neon close is part of this direction until it is proved. A standing seat
judges what the rules do not settle. It closes nothing itself: it asks through the owner's verbs, the same
close the collector uses, and the owner records who asked beside the proof.

An item that needs judgment is a fact on the card before it is an entry in the seat's queue, so a stalled
keeper delays an item and never loses it. Release is recorded per generation, so a new generation that starts
early cannot hide an earlier one that the host has not let go of.

```mermaid
flowchart TD
    Card["Lifecycle card"] --> Collector["Runtime owner's collector:<br/>settled predicate, grace by seat class, admitted holds"]
    Holds["Holds admitted with the owner: a standing tenure,<br/>a retained base, an armed watch, an open wait the session owns"] --> Collector
    Collector -->|"under the Send gate: a final recheck<br/>(Claude: a native readback)"| Verbs["The runtime owner's verbs:<br/>close, send, forget, hold, release"]
    Verbs --> Close["The runtime's own close"]
    Close --> Proof["Witnessed afterwards: exit, output drained, owner lock free,<br/>census by the generation's environment binding<br/>(it detects harm; it does not justify the close)"]
    Proof -->|"closed, with its proof and its typed decider"| Card
    Proof --> Release["Release, per generation: the host lets go of descriptors,<br/>tasks and the registered object; recorded as its own fact"]
    Release --> Card
    Collector -->|"raises an item: a refused or unjudgeable process,<br/>unknown too long, a zombie found by census,<br/>a generation not released, a store that grows"| Card
    Card --> Keeper["Keeper pass: card changes become facts for Program Core<br/>and the state machine; every Claude-host call bounded"]
    Keeper --> Items["The role's queue of items that need judgment"]
    Items --> Seat["Standing seat: a duty of the existing watch role"]
    Seat -->|"asks: an operator close, a steer, a hold or its release"| Verbs
    Seat --> ForDan["A card for Dan"]
    Keeper --> History["History: capture, verified originals, trim plan"]
    History -->|"asks, on its trim plan"| Forget["Host.forget, or the OpenCode service's DELETE"]
    Forget -->|"forgotten: the tombstone and its decider"| Card
```

## 4. The fault boundary: what runs on the host's core loop, and what may wait on it

The invariant: Neon traffic, Neon replies and a Neon fault never stall Claude sessions, the App or the
keeper. One host process serves both runtimes on one core loop, so the invariant is a promise about what may
run there, and it is read from the host's own counters. Whether Neon should instead have its own owner
process is not decided here (the Desk's ruling DR-20261205-128 holds that question).

```mermaid
flowchart TD
    subgraph CoreLoop["The host's core loop, shared by Claude and Neon: owner acts only"]
        Acts["Neon owner acts: launch, fork and its invocation check, resume,<br/>send admission, hooks, the bound context call, ACP frames,<br/>output ingestion, close, exit, the collector's pass"]
        Bounds["Each bounded, unproved until the build: work in proportion to what is new;<br/>no blocking wait (durability through the Syncer's group round, file I/O off the loop);<br/>replies bounded, no history in them"]
        Acts --- Bounds
    end
    subgraph ReaderSide["Reader processes, off the core loop"]
        Reads["Every stored Neon read: card, changes, select, inputs, events,<br/>turn_reply, receipt, stored context occupancy, the session inventory"]
        Paged["Bounded by the page or the cursor: no call returns every stored session,<br/>and a page costs its rows, by a kept order per execution, not the history"]
        Reads --- Paged
    end
    Callers["Waits, the App, History capture, memory ingest"] --> Reads
    HookProc["Neon hook processes"] --> Acts
    ContextProc["Neon context helper: a native boundary"] --> Acts
    Keeper["Keeper pass: every Claude-host call bounded"] --> Acts
    Keeper --> Reads
    OCObs["OpenCode observation: no Claude-host call,<br/>never behind one"] --> Service["OpenCode service"]
    CoreLoop -->|"the reading that fails when the invariant breaks"| Health["The host's own health: loop lag over the last 60 s,<br/>busy fraction, and every step of 50 ms or more with its verb"]
```
