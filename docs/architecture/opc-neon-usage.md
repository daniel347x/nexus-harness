# Neon usage: local meter, account registry and App projection

Beacon topic: `opc-neon-usage`. The before architecture is preserved in Git at `c4231e92`.

```mermaid
flowchart TD
    Requests["Existing CLI, App cache, sampler and live posture requests"]
    Batch["oc_subscriptions.read_all: request-driven batch owner"]
    Native["Official agy usage --json: current native login only"]
    Hour["oc_usage_neon.refresh_native_quota: durable global hourly reservation"]
    Saved["neon-native-quota.json: native observations and attempt clock"]
    Manual["neon-manual-calibration.json: named hand readings and pooled calibration"]
    Hand["Existing hand import: named observation or pooled calibration"]
    Host["Retained host SQLite execution, receipt, source and native records"]
    Scan["read_history / read_calls: read-only source references and usage revision checks"]
    Parse["_transcript: stat sources; verify old prefix and decode appended rows"]
    Scalars["neon-native-scalars.json: scalar cache"]
    SaveCache["read_history: save scalar cache only when changed"]
    History["parse_neon: separate pooled token diagnostic"]
    Registry["oc_subscriptions: one account registry, enrollment and operator declaration"]
    Adapter["Existing normalized subscription adapter"]
    Usage["oc.sh usage"]
    Sample["Existing quota sampler: preserve source clocks and provenance"]
    Posture["neon_logins / build_posture: account room and known burn only"]
    Cache["NeonUsage on ReadingCache: ordinary freshness 120 seconds"]
    App["UsageReadings.snapshot / existing GET /api/usage"]
    Rows["Shared account-switch.js neonRows"]
    Requests --> Batch
    Batch --> Hour
    Batch --> Registry
    Registry -->|"Operator declaration only"| Hour
    Hour --> Native
    Native --> Saved
    Hand --> Manual
    Manual --> Adapter
    Manual -->|"Pooled calibration only"| History
    Saved --> Adapter
    Host --> Scan
    Scan --> Parse
    Scalars -->|"Unchanged file identity reuses parsed scalars"| Parse
    Parse --> SaveCache
    SaveCache --> Scalars
    SaveCache --> History
    History --> Adapter
    Registry --> Adapter
    Adapter --> Usage
    Adapter --> Sample
    Adapter --> Posture
    Adapter --> Cache
    Cache --> App
    App --> Rows
    Rows --> Desktop["Existing desktop Usage reads; pending reads after 2 seconds"]
    Rows --> Phone["phoneReadUsage: 15 seconds in Context, 90 seconds in Chat"]
```

`oc_usage_neon` remains the one meter. `oc_subscriptions.read_all` triggers a native attempt
when due, before account discovery; there is no separate hourly poller. Its native owner
reserves an hour before invoking the official CLI. All callers, accounts, refreshes and
failures share that persistent reservation, including a failed attempt. Account discovery
alone reads saved state. No caller reads native credentials, calls a private backend directly
or switches authentication. Native help exposes no non-active quota selector.

The quota command reuses `claude_headless.antigravity.CLI`, the native host's canonical absolute executable,
so a service PATH without `~/.local/bin` still works. A missing executable is named in the saved failure
without retaining arbitrary command output; the reserved hour and prior observations remain intact.
The subprocess timeout is 30 seconds, and the persistent state lock spans the invocation.
CLI and posture subprocesses load the source selected by the published-source launcher.
The App imports the reader in process, so an already
running App needs its ordinary guarded restart to load a changed reader; no keeper restart is needed
for its fresh posture subprocess.

The native quota result may not identify its login. An explicit operator declaration, recorded after Dan signs in manually,
can attribute subsequent readings; it is not native identity verification. Earlier unattributed observations are not assigned
retroactively. The existing subscription registry owns labels, optional public identity references and the declaration.
Cached observations are measurement data, not a parallel account inventory. Native observations
and the hourly attempt clock live in `neon-native-quota.json`; named hand observations and
pooled calibration live separately in `neon-manual-calibration.json`.
`project_neon_reading` preserves original clocks and historical windows while clearing current
figures after a recorded reset.

The pooled token estimate stays a separate diagnostic. Live posture prefers named account
observations, then a fresh explicitly unattributed native observation, then the pooled host
estimate. Unknown identity is not the same as unavailable quota: an unattributed observation
can supply fallback family capacity. Missing usable observations add no room, and unknown
burn is null rather than zero. Sampled Neon rows are excluded from both live and historical
capacity arithmetic; replay imports no current normalized batch.

`NeonUsage` supplies the batch read and public projection, not another cache lifecycle. `ReadingCache` still owns locking,
refresh scheduling and one in-flight read. Named Claude and default App responses share that batch. Both devices reuse
their existing usage requests and one read-only renderer; no new route, browser poll or account-switch engine exists.

The App cache's ordinary freshness is 120 seconds; forced freshness and the minimum attempt
gap are 30 seconds. Desktop pending reads repeat after 2 seconds. The phone's existing
`phoneReadUsage` cadence is 15 seconds in Context or 90 seconds in Chat, with a 3 second retry
when the top-level usage response is refreshing. That pending check does not inspect nested
`neon.refreshing`. These layers are separate from the provider-wide hourly attempt.

## Retained-history cost is not an hourly quota read

`read_history` opens the host database read-only and rechecks retained execution, receipt
and source evidence on every call. Native usage scalar projections are memoized in memory
by database identity and the existing trigger-maintained `records_version` of their source
rows. Only changed record sets are JSON-decoded again; updates, deletes and replacements
invalidate them too. An older database without those triggers uses the original full query.
The revision is an input-change witness, not a lifecycle or program-state decision.

Recorded transcript paths are still checked against execution identity. `_transcript`
stats each source and reuses unchanged scalars. On growth, an in-memory hash verifies the
previous complete byte prefix before only the suffix is JSON-decoded. Prefix rewrites,
replacement and truncation replay the file; an unfinished trailing line stays pending.
Prefix verification still reads the old bytes, but does not decode them again. No transcript
text is retained in either memo.

The existing scalar cache is loaded under its lock and saved only when its file entries
changed. Retained source count, changed record sets, transcript bytes and cache size remain
separate scaling dimensions. The normalized batch can compute the pooled diagnostic even
when named observations exist. The hourly native-command reservation is independent.
No new store, pruning or session-reaping policy is introduced by this usage path.
