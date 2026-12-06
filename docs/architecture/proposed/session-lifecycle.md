# Proposed: session lifecycle for Claude Code, OpenCode and Neon

**Proposed, not built.** These diagrams belong to the design study [ap:E7O4O0] (rev 1) of the program
[ap:RE7EUZ]. They describe a direction, not the code. The current architecture is in the maintained diagrams
beside this folder: [opc-seat-lifecycle.md](../opc-seat-lifecycle.md), [opc-host-core.md](../opc-host-core.md),
[opc-claude-host-sessions.md](../opc-claude-host-sessions.md), [opc-neon-host.md](../opc-neon-host.md),
[opc-opencode-sessions.md](../opc-opencode-sessions.md), [opc-host-store.md](../opc-host-store.md),
[opc-program-core.md](../opc-program-core.md) and [opc-host-callers.md](../opc-host-callers.md). Nothing here
replaces them.

## 1. Four layers, and the ladder that releases a session

Running, idle, done and gone are facts on four different layers. A session leaves in three ordered steps:
its process is closed (R1), its working records are forgotten (R2), the space is reclaimed (R3). Closing a
process deletes nothing: the next input resumes the conversation in a new generation.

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
    Idle -->|"R1: settled for the class's grace, no hold, fresh native proof under the Send gate"| Closed
    Closed -->|"next input resumes: a new generation"| Open
    Live --> Captured
    Captured -->|"R2: History's trim plan, and no open obligation needs its receipts"| Forgotten
    Forgotten -->|"R3"| Space
```

## 2. One lifecycle card per session: who writes it, who reads it

The owner of a runtime's evidence writes the card at native boundaries. Every reader gets the stored card or
holds on its version. No read observes, reconciles or writes, and nothing polls live state.

```mermaid
flowchart LR
    subgraph Claude["Claude Code"]
        CF["Protocol frames and process exit"] --> CW["Host: NativeSession.project writes the card"]
    end
    subgraph Neon["Neon"]
        NF["ACP frames, hooks and process exit"] --> NW["Host: Runtime boundary handlers write the card<br/>an owner-side observer covers any fact with no boundary"]
    end
    subgraph OpenCode["OpenCode"]
        OF["Active inventory, session record, typed events"] --> OW["Program Core's one OpenCode reader writes the card"]
    end
    CW --> HostStore["Host store: cards and versions"]
    NW --> HostStore
    OW --> EngineStore["Engine store: cards and versions"]
    HostStore --> Reader["Reader processes: stored read and held change feed"]
    Reader --> Core["Program Core: the one cross-runtime read model"]
    EngineStore --> Core
    Reader --> Waits["Waits hold on a version"]
    Reader --> App["Manager App: held changes and pages"]
    Core --> Verdict["seat state and TurnEnd: one phase function of the card"]
    Core --> Machine["State machine for programs and decisions:<br/>coarse session facts in, holds out"]
```

## 3. Who decides, who acts, who judges

The check and the close are code and need no agent. The runtime's owner closes its own process, because only
it holds the Send gate and can take a fresh native proof at that instant. A standing seat judges what the
rules do not settle, and acts only through existing verbs.

```mermaid
flowchart TD
    Card["Lifecycle card"] --> Collector["Runtime owner's collector:<br/>settled predicate, grace by seat class, holds"]
    Holds["Holds: a standing tenure, a retained base,<br/>an armed watch, an open wait the session owns"] --> Collector
    Collector -->|"under the Send gate: fresh native proof,<br/>then the runtime's own close"| Close["Close"]
    Close --> Proof["Proof: exit witnessed, output drained,<br/>owner lock free, process-tree census empty"]
    Proof --> Card
    Card --> Keeper["Keeper pass: facts to Program Core and the state machine"]
    Keeper --> Items["Items that need judgment:<br/>a refused or unjudgeable process, unknown too long,<br/>a zombie found by census, a store that grows"]
    Items --> Seat["Standing seat: a declared role, woken by a duty"]
    Seat -->|"existing verbs only: operator close, a steer, a card for Dan"| Collector
    Keeper --> History["History: capture, verified originals, trim plan"]
    History -->|"Host.forget or native DELETE"| Forgotten["Forgotten"]
```
