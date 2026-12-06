# Proposed: session lifecycle for Claude Code, OpenCode and Neon

**Proposed, not built.** These diagrams belong to the design study [ap:E7O4O0] (rev 2) of the program
[ap:RE7EUZ]. They describe a direction, not the code. The current architecture is in the maintained diagrams
beside this folder: [opc-seat-lifecycle.md](../opc-seat-lifecycle.md), [opc-host-core.md](../opc-host-core.md),
[opc-claude-host-sessions.md](../opc-claude-host-sessions.md), [opc-neon-host.md](../opc-neon-host.md),
[opc-opencode-sessions.md](../opc-opencode-sessions.md), [opc-host-store.md](../opc-host-store.md),
[opc-program-core.md](../opc-program-core.md) and [opc-host-callers.md](../opc-host-callers.md). Nothing here
replaces them.

## 1. Four layers, and the ladder that releases a session

Running, idle, done and gone are facts on four different layers. A session leaves in three ordered steps:
its process is closed (R1), its working records are forgotten (R2), the space is reclaimed (R3). Closing a
process deletes nothing: the next input resumes the conversation in a new generation. A closed process and
what the host still holds for it are two facts: a live measurement saw the host release a closed Neon
generation's output descriptors about three minutes after its processes were gone.

```mermaid
flowchart TD
    subgraph Turn["Turn and work, per episode"]
        Open["Episode open: running"]
        Waiting["Background work or a wake pending: waiting"]
        Idle["Episode closed, work positively empty: idle"]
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
    Open --> Waiting --> Idle
    Open --> Idle
    Idle --> Done
    Alive --> Closed
    Closed --> Released
    Idle -->|"R1: settled for the class's grace, no hold, rechecked under the Send gate;<br/>safe only under the premise that a settled session starts no work by itself"| Closed
    Closed -->|"next input resumes: a new generation"| Open
    Live --> Captured
    Captured -->|"R2: History's trim plan; whoever depends on a record<br/>has taken its own copy first"| Forgotten
    Forgotten -->|"R3"| Space
```

## 2. One lifecycle card per session: one writer, one way to read

Only the owner of a runtime's evidence writes a session's card, at native boundaries. Nobody else sets a
session's state: everyone else asks the owner for an act (close, send, forget), and the owner records the
result and who asked. Everyone reads a card the same way, through one read interface with one call, one held
change feed and one format. The cards live with their writers, in two stores: Claude's and Neon's in the
host's store, OpenCode's in the engine's store, because the Claude host does not host OpenCode. The interface
hides which store answers. No read of a card observes, reconciles or writes.

One observer per runtime keeps the card current. For OpenCode that observer is a poller, Program Core's
existing reader, because the service offers no reliable event replay. It makes no call to the Claude host and
never waits behind one. A card whose writer is stalled or down shows its age and reads `unknown`, never a
stale `idle`; a caller that needs an answer now makes one fresh observation through the same code.

```mermaid
flowchart LR
    subgraph Writers["One writer per runtime: the owner of its evidence. Nobody else writes a card"]
        CW["Claude Code: the host's NativeSession.project,<br/>at protocol frames and process exit"]
        NW["Neon: the host's Runtime boundary handlers,<br/>at ACP frames, hooks and process exit<br/>(an owner-side observer only if a measurement finds a fact with no boundary)"]
        OW["OpenCode: Program Core's one reader polls the service<br/>on its own cadence, never behind a Claude-host call"]
    end
    Actors["Everyone else: the watch seat, a Manager by hand,<br/>a steer, History"] -->|"ask the owner for an act: close, send, forget;<br/>the owner records the result and who asked"| Writers
    CW --> HostStore["Host store: Claude and Neon cards, with versions"]
    NW --> HostStore
    OW --> EngineStore["Engine store: OpenCode cards<br/>(Meta's existing session row), with versions"]
    HostStore --> Reader["Reader processes: stored read and held change feed,<br/>off the host's core loop"]
    Reader --> Interface["ONE read interface, at the seat_turn seam:<br/>card(session) and changes(cursor), held;<br/>one format: identity, process, episode, work, holds,<br/>store identity, version, coverage and age"]
    EngineStore --> Interface
    Interface --> Waits["Waits: hold on a version"]
    Interface --> App["Manager App: held changes and pages"]
    Interface --> Verdict["seat state and TurnEnd:<br/>one phase function of the card"]
    Interface --> Core["Program Core: the cross-runtime index<br/>of programs, sockets and legs"]
    Core --> Machine["State machine for programs and decisions:<br/>coarse session facts in, holds out"]
```

## 3. Who decides, who acts, who judges

The check and the close are code and need no agent. The runtime's owner closes its own process, because only
it holds the Send gate and can recheck at that instant. The gate excludes our inputs and holds, not work the
runtime starts by itself. Claude's close rests on its qualified envelope and a native readback. For Neon that
premise is unproved, and no automatic Neon close is part of this direction until it is proved. A standing seat
judges what the rules do not settle. It closes nothing itself: it asks the owner through existing verbs, and
the owner records who asked beside the proof.

An item that needs judgment is a fact on the card before it is an entry in the seat's queue, so a stalled
keeper delays an item and never loses it.

```mermaid
flowchart TD
    Card["Lifecycle card"] --> Collector["Runtime owner's collector:<br/>settled predicate, grace by seat class, admitted holds"]
    Holds["Holds admitted with the owner: a standing tenure,<br/>a retained base, an armed watch, an open wait the session owns"] --> Collector
    Collector -->|"under the Send gate: a final recheck<br/>(Claude: a native readback), then the runtime's own close"| Close["Close"]
    Close --> Proof["Witnessed afterwards: exit, output drained, owner lock free,<br/>census by the generation's environment binding<br/>(it detects harm; it does not justify the close)"]
    Proof -->|"closed, with its proof and its decider"| Card
    Proof --> Release["Release: the host lets go of descriptors, tasks and the<br/>registered object; recorded as its own fact"]
    Release --> Card
    Collector -->|"raises an item: a refused or unjudgeable process,<br/>unknown too long, a zombie found by census, a store that grows"| Card
    Card --> Keeper["Keeper pass: card changes become facts for Program Core<br/>and the state machine; every Claude-host call bounded"]
    Keeper --> Items["The role's queue of items that need judgment"]
    Items --> Seat["Standing seat: a duty of the existing watch role"]
    Seat -->|"asks the owner through existing verbs:<br/>an operator close, a steer, a card for Dan"| Collector
    Keeper --> History["History: capture, verified originals, trim plan"]
    History -->|"asks for Host.forget or the native DELETE"| Forgotten["Forgotten"]
```

## 4. The fault boundary: what runs on the host's core loop, and what may wait on it

The invariant: Neon traffic, Neon replies and a Neon fault never stall Claude sessions, the App or the
keeper. One host process serves both runtimes on one core loop, so the invariant is a promise about what may
run there, and it is read from the host's own counters. Whether Neon should instead have its own owner
process is not decided here (the Desk's ruling DR-20261205-128 holds that question).

```mermaid
flowchart TD
    subgraph CoreLoop["The host's core loop, shared by Claude and Neon: owner acts only"]
        Acts["Neon owner acts: launch, fork, resume, send admission, hooks,<br/>ACP frames, close, exit, the collector's pass"]
        Bounds["Each bounded, unproved until the build: work in proportion to what is new;<br/>no blocking wait (durability through the Syncer's group round, file I/O off the loop);<br/>replies bounded, no history in them"]
        Acts --- Bounds
    end
    subgraph ReaderSide["Reader processes, off the core loop"]
        Reads["Every stored Neon read: card, changes, select, inputs, events,<br/>turn_reply, context occupancy, the session inventory"]
        Paged["Paged and filtered: no call returns every stored session;<br/>a page costs its rows, by a kept order per execution, not the history"]
        Reads --- Paged
    end
    Callers["Waits, the App, History capture, memory ingest"] --> Reads
    HookProc["Neon hook processes"] --> Acts
    ContextProc["Neon context helper"] --> Reads
    Keeper["Keeper pass: every Claude-host call bounded<br/>(25 s a call, 60 s a pass)"] --> Acts
    Keeper --> Reads
    OCObs["OpenCode observation: no Claude-host call,<br/>never behind one"] --> Service["OpenCode service"]
    CoreLoop -->|"the reading that fails when the invariant breaks"| Health["The host's own health: loop lag over the last 60 s,<br/>busy fraction, and every step of 50 ms or more with its verb"]
```
