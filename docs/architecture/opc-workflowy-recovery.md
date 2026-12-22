# Script-side Workflowy invocation recovery

Tags: `opc-workflowy-recovery`.
Supporting tag: `opc-basic`.
The OpenCode plugin is a separate reader, documented in
[`../workflowy-invocation.md`](../workflowy-invocation.md); this diagram covers
the Python adapters, not that plugin.

## Current production path

This diagram describes `scripts/workflowy_invocation.py` and its adapter
edges at commit `1e1e1e10609c5cb84451b772c456ad1d3d2265fe`.
Those files are unchanged from the diagnosis's companion pin
`c07b819266fd4ecce3cb75bf302db3b7ea377b66`.

```mermaid
flowchart TD
    Callers["Scripts, including oc_export.Source"]
    SDK["oc_view.Workflowy: SDK client"]
    Stdlib["oc_common.WorkflowyHTTP or oc_view.WorkflowyHTTP: stdlib framing"]
    Loop["workflowy_invocation.call_with_recovery"]
    Identity["One canonical invocation key; copied arguments; sticky intent"]
    Send["Adapter _send_tool and actual MCP request"]
    Error["SDK MCPError or RPCFailure carrying the JSON-RPC error"]
    Leaves["_leaves preserves an adapter or RPC envelope before its cause"]
    NotSent["not_sent and _not_sent_one"]
    Loss["transport_loss"]
    Reopen["Existing recovery sleep and generation-aware _reopen"]
    Typed["Existing structured NEXUS results and conclusive outcomes"]
    Done["Return complete result or raise the original final error"]
    Callers --> SDK --> Loop
    Callers --> Stdlib --> Loop
    Loop --> Identity --> Send
    Send --> Error --> Leaves
    Leaves --> NotSent
    Leaves --> Loss
    NotSent -->|"Direct connect or exact session-rejection evidence"| Reopen
    Loss -->|"Possible send: retain or enter recover intent"| Reopen
    Reopen --> Loop
    Send --> Typed --> Done
    Leaves -->|"Unrecognized RPC error"| Done
```

Both adapters use the one `call_with_recovery` implementation. The SDK adapter
preserves MCP errors. The stdlib adapters parse the matching JSON or SSE
JSON-RPC response and raise `RPCFailure(error)` without discarding its data.
The two stdlib adapter definitions have their own existing framing, but
neither has its own invocation-recovery algorithm.

The loop validates or mints one `nxi1-UUIDv4` identity and copies semantic
arguments before its first await. It retains that key across reopen attempts.
A possibly sent keyed operation changes intent to `recover`; a later
rejection does not restore `invoke`. An unkeyed ambiguous write raises the
existing `OutcomeUnknown` instead of being blindly executed again.

## The current not-sent reader

`not_sent` requires every leaf of an exception group to pass `_not_sent_one`.
`_leaves` preserves `TransportFailure`, `RPCFailure`, `ReplyTooLarge` and a
structured SDK error before following an incidental socket cause.
`_not_sent_one` recognizes explicit adapter `TransportFailure.not_sent`,
direct refused/connect-only exceptions and the existing exact structured
session-rejection contract. It does not read arbitrary RPC `error.data` as a
private-hop not-sent discriminator. A generic frontend `-32603` connection
error therefore remains final today.

`call_with_recovery` separately handles existing typed restart, unknown and
conflict outcomes and the existing retryable not-sent result form. That result
branch does not make a new RPC error-data discriminator readable by itself.
`transport_loss` is the existing possible-send recovery classifier, not proof
of absence of an effect. No new reader, replay policy or timeout is described
by this current-state diagram.

## Lifetime and source anchors

Adapters own their connection, framing locks and generation-aware reopen.
Stdlib framing remains shielded until its thread and pending task complete;
SDK calls keep their existing session ownership. Recovery uses inherited
observer checks and backoff, without imposing a new in-flight deadline.
The execution daemon remains the only effect and receipt owner.

- `scripts/workflowy_invocation.py`: `call_with_recovery`, `not_sent`,
  `_not_sent_one`, `_leaves`, `transport_loss`, `connect_with_retry`,
  `arguments`, `tool_error`.
- `scripts/oc_view.py`: `Workflowy`, `WorkflowyHTTP`, `_reopen`, `_send_tool`.
- `scripts/oc_common.py`: `WorkflowyHTTP`, `_post`, `_rpc`, `call`.
- `scripts/oc_export.py`: caller only; no reader or recovery change is needed.
