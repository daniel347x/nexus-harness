# Manager launch, conversation and sub-session architecture

Beacon topics: `opc-manager`, with the existing `opc-pane`, `opc-rows`,
`opc-claude-seats` and `opc-seat-lifecycle` topics for their deeper concerns.

This diagram describes the combined Host, CLI and App implementation. The
public native Manager self-fork entry uses current-invocation evidence from the
existing Host call owner. The one supervisor contains separate existing runtime owners.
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
    ClaudeControl["Claude Host.dispatch<br/>send, receipt and reconnect"]
    Store["Store: committed native rows, input receipts and execution facts"]
    Rows["Runtime.events: immutable stored native conversation pages"]
    NativeReduce["reduce_antigravity: one stored-prefix reducer and witness"]
    Memory["Manager memory and Desk: exact L1 words, L3 prose and conversation feed"]
    History["History capture, sweep, export and rebuild: native live copy kept"]
    HistoryView["HistoryArchive: existing read-only viewer and permanent item keys"]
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
    Call["Runtime.pre_tool and bound fork_call: current invocation, original shell words"]
    Cut["snapshot_fork_provenance: qualified delivery inside the committed prefix"]
    Unknown["Child-local required unresolved delivery: never manufactured as delivered"]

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
    UIFork --> Call --> Fork
    Fork --> CCFork
    Fork --> OCFork
    Native --> ACP --> Store
    Store --> Rows
    Rows --> NativeReduce
    NativeReduce --> Memory
    NativeReduce --> History --> HistoryView
    Rows --> Bridge
    Native --> Identity
    View -->|"Explicit idle Send or same-execution reconnect"| Bridge
    Bridge -->|"Antigravity send, receipt and resume operations"| ACP
    Bridge -->|"Claude Send, receipt and reconnect"| ClaudeControl
    ClaudeControl -->|"NativeSession.send and Host.reconnect"| CC
    Fork -->|"Existing native fork operation"| ACP
    Store --> Cut
    Cut -->|"Proved parent delivery stays provenance-only"| ACP
    Cut -->|"Unproved, compacted or lost continuity"| Unknown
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
  those identities through their existing delivery owners. Native Manager steers
  automatically use the existing `agy_queue` wait and typed busy retry, including
  direct-primary and delivery-table at-once notices. At once bypasses Inbox
  batching; it does not inject into an active ACP turn. The existing `--max`
  deadline still reports an unsent message explicitly if the turn does not end.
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

The public Manager self-fork command binds execution, generation, native
conversation and current native call through an invocation-only environment
binding. The Host retains immutable original arguments separately from rewritten
arguments; the existing matcher checks those original title and kind words.
The existing per-Manager lock claims a generation and call once before native
fork. Final PostToolUse or a completed native update ends call authority, not
initial non-daemon background return. Older identical commands and a generation
binding alone are not current-call proof. One official-native carriage check
established foreground and background overwrite behavior before this extension.
No wrapper file, process registry, timestamp rule or foreground-only restriction
is introduced.

At the fork cut, historical delivery, current residency and fresh child delivery
are separate facts. An uncommitted native frontier keeps the parent's observation
pending; it does not revoke an already proved consuming invocation inside the
same intact prefix and context epoch. The existing snapshot owner records that
qualified parent delivery as provenance only, without re-injection or a fabricated
child delivery receipt. Genuine unknown, incomplete, compacted, in-flight and
lost-continuity cases remain child-local required unresolved records. The child's
own task still needs its actual delivery, Result and clean lifecycle settlement.

The combined branch is not production activation or live acceptance. Guarded
Host and App activation and the bounded addressed Manager proof remain separate
obligations; source-map refresh belongs to the program Conductor.

The essentials extension shares one `reduce_antigravity` over the Host's stored
conversation classifier between live Desk/memory readers and History capture.
Only explicit native user inputs and planner prose become turns; existing sender,
scripted-input and Reply classification still decides Dan's L1 words. The exact
native UUID refs and clocks survive archive export and rebuild. The existing
History viewer reads Neon through its shared host-shaped lane, with no live Send
authority. Native originals and restore remain unimplemented, so Neon is
explicitly trim-exempt. No interrupt, ACP mid-turn injection or model-switch
engine is added.
