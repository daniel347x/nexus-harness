# Workflowy invocation identity in OpenCode

`plugins/mcp-fetch-timeout.ts` owns both the existing MCP `timeout: false` fix and Workflowy logical-call identity.
It is already registered by OpenCode's automatic `plugins/*.ts` discovery; `config/opencode.json` deliberately keeps
`plugins: []`. Do not add a configured standalone-file path: OpenCode 2.0.24 rejects configured file paths (only
directories are accepted). The restart script installs the file and checks it on its throwaway server before
touching the live service. Activate with a real OpenCode restart (`restart_oc_server.sh --warm` lets workers
keep running); no daemon restart is needed for this plugin itself.

Hot installation into a process that loaded the earlier timeout-only plugin does not activate
invocation recovery. Its retained state is extended safely and calls continue unkeyed, with the
existing timeout fix. Core has already captured that old fetch callable; replacing global fetch
cannot upgrade it. The first activation of invocation recovery therefore needs a
**real OpenCode restart**, not `restart_oc_server.sh --activate` alone. Reloading an already
invocation-aware wrapper preserves its global capability and invocation maps;
hook-local in-flight adoption across plugin replacement is not qualified here.
Use `--warm` for that process replacement, or the default guarded restart when a quiet restart is intended;
neither is a hot-reload guarantee.

**On OpenCode 2.2** the MCP service sends through a fetch it captures before plugin setup, so the fetch wrapper
described below sees no MCP traffic: its capability learning, refused-connection retry, receipt recovery and
adoption do not run (to-do [ap:UNAZ5W]). `tool.execute.before` still keys every call, and core's session-expiry
reconnect re-runs a call with that key. The not-sent retry lives at the tool layer instead: a `tool.transform`
wraps each Workflowy family tool's `execute` (`retryNotSent`) and re-runs the same input, so the same key, only
when the failure is exactly OpenCode's connection-refused message (no TCP connection, so nothing was sent), at
most ten attempts over about 90 s. A reset or closed connection, a timeout or any other failure may have been
sent and reaches the model unchanged. Checks: `node --test scripts/test_workflowy_notsent_retry.mjs`; upgrade
SOURCE group UP-17 guards the seam and the message chain the match reads.

For the eight Workflowy family tools, `tool.execute.before` replaces the **input core actually runs** with a copy
carrying `params._nexus = {protocol: 1, invocation_id: "nxi1-<UUIDv4>", intent: "invoke"}`. The key belongs to the
session, assistant message and provider tool-call id, not to the arguments. Two intentional identical calls have
different keys. Object params, lexical JSON-object-string params and the zero-argument render forms are supported.
String params retain their other bytes, including numbers.

The fetch wrapper learns support from `_meta["workflowy-nexus/invocation"]` in **that MCP session's initialize
reply**. It sends the carrier only to sessions advertising protocol 1. An old daemon gets the original call,
unkeyed. A `forbidden_parameter` naming `_nexus` invalidates that session's capability and safely resends a fresh
call unkeyed. If an earlier keyed write may already have run, falling back to a daemon without receipts instead
returns `upstream_outcome_unknown`; it never converts a receipt lookup into an unkeyed write.

Recovery stays inside the original SDK abort signal and one-hour execution budget:

- A refused connection is retried. Typed `restarting`/`outcome: not_sent` waits `retry_after` and retries the same key.
- Core owns stale-session 404 replacement and its one-shot replay; the fetch seam keeps the same key and intent.
- A keyed request whose reply is lost is retried with **`intent: recover`**, never a new invocation. This lookup
  returns the retained receipt or a conclusive unknown outcome. Restarting during recovery does not turn it back
  into `invoke`. A missing receipt never executes work.
- If core cannot complete recovery (for example, it closes a sibling transport), `execute.after` keeps the
  unresolved logical key. Every byte-identical model re-issue bound while it is unresolved, including overlapping
  pending recoveries, keeps it with sticky `recover` (or `invoke` if the only attempts were proven refused).
  Each hook binding finishes separately; one sibling's cleanup cannot evict another's transport association.
  A conclusive delivered answer, including a failed receipt, conflict or unknown result, ends adoption; a parsed
  reply lost by core does not. Stale sibling cleanup cannot reopen it. The next identical call after resolution
  is new; initially intentional identical concurrent calls do not share keys.
- Unkeyed ambiguous writes are not retried. Other MCP tools, model requests and the other plugins are unchanged.

For these Workflowy calls (keyed or compatibility-unkeyed), the wrapper inspects a clone through the matching JSON-RPC response before returning the
original response to the SDK. JSON and SSE bytes are preserved, but this buffers the original branch until its
reply is known; SSE progress does not reach the SDK ahead of that reply. No new size limit, timeout or deadline
is introduced. The existing MCP idle-timeout fix and all configured hour budgets remain unchanged.

**Core gaps remain:** OpenCode does not self-heal a failed first connection. The seat-side `wait_quick_mcp` handles
that narrow case: it POSTs the same folder's connect route, waits the existing five-second settle inside `max_s`,
re-observes connected status, then lets the original prompt go once. This is not a plugin/core repair or a fresh
folder/session/host restart. Reconnect can close in-flight sibling transports; failed/recovering servers lose their
last tool catalog. The plugin does not restart OpenCode, manufacture a catalog or change core. An unresolved call
whose tools disappeared needs core reconnection before its model can re-issue it. Invocation/adoption memory lives
for the OpenCode process, not across an OpenCode restart.

`WORKFLOWY_MCP_HTTP_STATELESS=1` remains off. It removes the stale-session 404, not lost replies, failed catalogs
or job loss, and is not needed by the identity protocol. Synthetic sessionless cases are covered, not a real
stateless-daemon qualification; do not treat that fixture as permission to toggle the live daemon.

The script-side `WorkflowyHTTP` and SDK `Workflowy` clients share `workflowy_invocation.py`.
An exact JSON-RPC invalid-request (`-32600`) session rejection, including `Session not found`,
reopens the session under the same key. It proves only that attempt was rejected: any earlier
possibly sent attempt keeps `recover` intent. A tool/application error or matching words alone
are not this rejection. Scoped observer budgets retain one absolute deadline across recovery,
including nested initialization; they never cancel in-flight framing or ordinary unbounded calls.
Portable adapter checks do not qualify native restart recovery or successor startup time.

Checks: `node --test scripts/test_workflowy_invocation.mjs`, targeted `scripts/test_oc_upgrade_checks.py` and
`scripts/test_opencode_server.py`. Upgrade SOURCE group UP-14 guards the consumed hook input, after-hook identity
and lazy global-fetch seam; SOURCE checks are not a replacement for matching-binary qualification.
