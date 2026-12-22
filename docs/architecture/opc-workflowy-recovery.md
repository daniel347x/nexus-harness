# Script-side Workflowy invocation recovery

Tags: `opc-workflowy-recovery`.
Supporting tag: `opc-basic`.
The OpenCode plugin is a separate reader, documented in
[`../workflowy-invocation.md`](../workflowy-invocation.md); this diagram covers
the Python adapters, not that plugin.

## Python recovery path

This diagram describes the reader repair under UnitSpec [ap:5DMOKY] revision 1.
Publication and activation are separate acts; this document does not attest
that a running process has loaded these bytes.

```mermaid
flowchart TD
    SDK["Workflowy SDK adapter: MCPError.error"]
    HTTP["WorkflowyHTTP stdlib adapters: RPCFailure.error"]
    Leaves["Existing _leaves: retain authoritative RPC envelope"]
    Reader["One not_sent reader; _not_sent_one adds the exact three-member RPC predicate"]
    Loop["Existing call_with_recovery; same canonical key and sticky intent"]
    Reopen["Existing backoff and generation-aware reopen"]
    Backend["NEXUS public endpoint; sole effect owner remains private"]
    Final["Existing final results, receipt lookup and unknown outcomes"]
    SDK --> Leaves
    HTTP --> Leaves
    Leaves --> Reader --> Loop
    Loop -->|"This attempt not sent; do not reset earlier recover intent"| Reopen --> Loop
    Loop --> Backend
    Backend --> Final
    Leaves -->|"Received or ambiguous error: unchanged existing treatment"| Final
```

All four routes use the one `call_with_recovery` implementation:
`oc_common.WorkflowyHTTP`, `oc_view.WorkflowyHTTP`, and `oc_view.Workflowy`
with full FastMCP or lightweight MCP SDK sessions. SDK errors retain their
envelope. Both stdlib definitions parse the matching JSON or SSE response and
raise `RPCFailure(error)` without discarding data. No adapter gains a reader
or a separate recovery algorithm.

The loop validates or mints one `nxi1-UUIDv4` identity and copies semantic
arguments before its first await. It retains that key across reopen attempts.
A possibly sent keyed operation changes intent to `recover`; a later
rejection does not restore `invoke`. An unkeyed ambiguous write raises the
existing `OutcomeUnknown` instead of being blindly executed again.

## One exact not-sent reader

`not_sent` requires every leaf of an exception group to pass `_not_sent_one`.
`_leaves` preserves `TransportFailure`, `RPCFailure`, `ReplyTooLarge` and a
structured SDK error before following an incidental socket cause.
`_not_sent_one` retains explicit adapter `TransportFailure.not_sent`, direct
refused/connect-only exceptions and existing session-rejection evidence.
It additionally accepts an RPC error only when numeric `error.code` equals
`-32603`, `error.data` is a dict, and that dict has all three values:

```json
{"code": "upstream_not_sent", "outcome": "not_sent", "retryable": true}
```

Boolean `True` is required by identity, not truthiness: numeric `1`, strings,
false, null and missing members do not satisfy this case. Extra unrelated
keys are accepted. The message is not read. A received authoritative envelope
outranks an incidental connect cause, and a mixed safe/ambiguous exception
group remains unsafe.

`call_with_recovery` separately handles existing typed restart, unknown and
conflict outcomes and the existing retryable not-sent result form. That result
branch and the new RPC case retain their existing precedence and one recovery
policy. The executable recovery-loop body is unchanged.
`transport_loss` is the existing possible-send recovery classifier, not proof
of absence of an effect. No new reader, replay policy, timeout or runtime
state is introduced.

An old frontend with this reader behaves as before. An old reader receiving
the new marker fails conservatively; both repositories must land and pass
the joined proof before the repair is complete.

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

## Focused verification and external join

Use `bash scripts/run_tests.sh scripts/test_workflowy_invocation.py
scripts/test_workflowy_endpoint.py scripts/test_workflowy_read.py`, with
`OC_PY` selecting the supported pair's SDK-equipped WSL interpreter.
The invocation tests use the real adapters and disposable `serving(peer)`
HTTP fixture for same-key retry, copied arguments, sticky recover, conclusive
outcomes, exact marker semantics and authoritative envelopes.

The NEXUS join owner separately runs
`scripts/test_workflowy_invocation.py::test_external_nexus_private_not_sent_recovery`
through that runner. `OC_NEXUS_JOIN_CONFIG` names a test-only JSON file with
`endpoint`, `token`, `adapter` (`http`, `view-http`, `fastmcp`, or `sdk`) and
`join_case` (`initial collision` or `earlier loss`). It selects only a
disposable native fixture, stages temporary endpoint configuration and calls
`system / effect` with `join_case` and `text: once`. The child observes actual
adapter sends and prints `J1_COMPANION_EVIDENCE`; native fixture ledgers prove
the private request/effect counts. Ordinary runs skip this external case;
that skip is not joined evidence. No production endpoint configuration changes.
