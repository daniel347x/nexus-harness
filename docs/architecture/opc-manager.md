# Manager launch, conversation and sub-session architecture

Beacon topics: `opc-manager`, with the existing `opc-pane`, `opc-rows`,
`opc-claude-seats` and `opc-seat-lifecycle` topics for their deeper concerns.

This diagram describes the combined Host, CLI and App implementation. The
public native Manager self-fork entry still needs its current-invocation binding;
the dashed edge below is not implemented. The one supervisor contains separate existing runtime owners.
A host execution ID is not a native conversation ID. Stored conversation
projection is not live observation or permission to wake a conversation.

```mermaid
flowchart TD
    UI["Desktop and phone: New Manager or new sub-session"]
    Route["Handler._claude_launch_route"]
    Launch["claude_launch.launch_manager: UUID, name and typed Manager number"]
    Prompt["compose_manager_prompt: shared Manager doctrine and Claude overlay"]
    NeonPrompt["compose_agy_manager_prompt: same doctrine, native appended overlay"]
    CC["Claude host: Manager, cc-UUID"]
    OC["OpenCodeManagers: Manager, ses_ID"]
    Native["Antigravity Runtime: Manager or worker, agy-UUID"]
    ACP["Existing ACP owner: launch, send, resume and native fork"]
    Store["Store: committed native rows, input receipts and execution facts"]
    Rows["Runtime.events: immutable stored native conversation pages"]
    Bridge["ClaudeList and ClaudeFacade: shared host bridge"]
    View["Existing conversation rows and desktop or phone presenter"]
    Identity["oc_managers: discovery, typed Manager identity and primary"]
    Steer["oc_steer: Manager routing and shared send engines"]
    Door["Engine Door and Inbox reply reader"]
    Bells["Manager doorbell identity and handover"]
    Fork["start_manager_fork: caller proof, result, packet and bell"]
    CCFork["Existing Claude native fork"]
    OCFork["Existing OpenCode Manager fork"]
    UIFork["Manager asks to fork its own conversation"]

    UI --> Route --> Launch --> Prompt --> CC
    Launch --> NeonPrompt --> Native
    UI --> OC
    CC --> Bridge --> View
    OC --> View
    CC --> Identity
    OC --> Identity
    Identity --> Steer
    Identity --> Door
    Identity --> Bells
    UIFork --> Fork
    Fork --> CCFork
    Fork --> OCFork
    Native --> ACP --> Store
    Store --> Rows
    Rows --> Bridge
    Native --> Identity
    View -->|"Explicit idle Send or same-execution reconnect"| Bridge
    Bridge -->|"Existing send, receipt and resume operations"| ACP
    Fork -. "Current-invocation binding unfinished" .-> ACP
```

## Owners and interfaces

- The host owns native execution, durable input identity, process generations,
  receipt reconciliation and native fork or resume. Antigravity already uses
  this host and its existing ACP owner. It is not an OpenCode session.
- The App's host bridge owns opaque browsing and Send handles. Its conversation
  projection feeds the existing row contract and presenters. A browser selects
  a conversation; only an explicit Send reconnects a sleeping Manager.
- `SessionNames` and immutable launch labels carry a typed Manager number.
  Display names do not grant Manager authority.
- `oc_managers` discovers Managers and supplies caller identity and primary
  selection. Steers, the Engine Door, Inbox replies and Desk delivery consume
  those identities through their existing delivery owners.
- The Manager self-fork entry owns its call proof, result page, inherited-read
  packet and one doorbell. Native fork transport remains the runtime's job.

## Integrated connections and remaining proof

The existing App launch picker and host bridge now carry native Manager
identity. Antigravity accepts a Manager role and exposes stored
conversation pages alongside its existing feed, receipts, turn reply readback,
idle-only Send and native fork/resume. The App retains ownership of opaque
authority, permanent item keys and the existing semantic row contract.

Typed `agy-` Manager discovery, explicit routing, doorbell identity, Inbox reply
readback and the one Engine Door adapter use the existing native paths. A
Manager fork remains a worker with scoped relay authority, never another
primary or standing holder. Permanent live session keys, including sidebar
stars, use `antigravity:agy-<host UUID>` without adding History ingestion.

The public Manager self-fork command is still unfinished. A generation binding
and an older identical hook do not prove which shell invocation called it.
One private official-native carriage check must establish the missing transport
fact before the current-call binding is selected. There is no adopted wrapper,
process registry, timestamp rule or foreground-only restriction.

The combined branch is not production activation or live acceptance. Guarded
Host and App activation and the bounded addressed Manager proof remain separate
obligations; source-map refresh belongs to the program Conductor.

History archiving and Desk transcript-memory indexing are outside the trial.
The trial's interaction scope is idle-Send, not a new interrupt, mid-turn steer
or model-switch engine.
