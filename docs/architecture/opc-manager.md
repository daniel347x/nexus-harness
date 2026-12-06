# Manager launch, conversation and sub-session architecture

Beacon topics: `opc-manager`, with the existing `opc-pane`, `opc-rows`,
`opc-claude-seats` and `opc-seat-lifecycle` topics for their deeper concerns.

This diagram describes the maintained implementation. The baseline is main
`f082794c`, before the Neon Manager trial. It deliberately shows missing Neon
Manager connections rather than implying that its working worker runtime is a
working Manager.

```mermaid
flowchart TD
    UI["Desktop and phone: New Manager or new sub-session"]
    Route["Handler._claude_launch_route"]
    Launch["claude_launch.launch_manager: UUID, name and typed Manager number"]
    Prompt["compose_manager_prompt: shared Manager doctrine and Claude overlay"]
    CC["Claude host: Manager, cc-UUID"]
    OC["OpenCodeManagers: Manager, ses_ID"]
    Native["Antigravity Runtime: worker, agy-UUID"]
    ACP["Existing ACP owner: launch, send, resume and native fork"]
    Store["Store: committed native rows, input receipts and execution facts"]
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
    Store -. "No Manager role or conversation projection yet" .-> Bridge
    Native -. "Not discovered as a Manager" .-> Identity
    Fork -. "No Manager self-fork route yet" .-> ACP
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

## Baseline gaps

The App's launch picker and launch route select Claude or OpenCode. Its host
reader speaks Claude records and rows. Antigravity has a separate stored feed,
committed native records, turn reply readback, idle-only Send and native
fork/resume, but no Manager role or App conversation projection.

Manager discovery and authority omit `agy-` Managers. Manager routing,
doorbell identity, Inbox reply readback and the Manager self-fork entry still
need that identity connected to their existing native paths. The Engine Door's
Antigravity adapter is coordinated with its standing-seat owner, not duplicated
here.

History archiving and Desk transcript-memory indexing are outside the trial.
The trial's interaction scope is idle-Send, not a new interrupt, mid-turn steer
or model-switch engine.
