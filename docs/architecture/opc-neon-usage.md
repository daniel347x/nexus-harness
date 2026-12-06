# Neon usage: local meter, account registry and App projection

Beacon topic: `opc-neon-usage`. The before architecture is preserved in Git at `c4231e92`.

```mermaid
flowchart TD
    Native["Official agy usage --json: current native login only"]
    Hour["oc_usage_neon.refresh_native_quota: durable global hourly reservation"]
    Saved["Private quota observations: original clocks and account attribution"]
    Hand["Existing hand import: named observation or pooled calibration"]
    History["Existing read_history / parse_neon: pooled token diagnostic"]
    Registry["oc_subscriptions: one account registry, enrollment and operator declaration"]
    Adapter["Existing normalized subscription adapter"]
    Usage["oc.sh usage"]
    Sample["Existing quota sampler: preserve source clocks and provenance"]
    Posture["neon_logins / build_posture: account room and known burn only"]
    Cache["NeonUsage adapter on existing ReadingCache lifecycle"]
    App["UsageReadings.snapshot / existing GET /api/usage"]
    Rows["Shared account-switch.js neonRows"]
    Registry --> Hour
    Hour --> Native
    Native --> Saved
    Hand --> Saved
    Saved --> Adapter
    History --> Adapter
    Registry --> Adapter
    Adapter --> Usage
    Adapter --> Sample
    Adapter --> Posture
    Adapter --> Cache
    Cache --> App
    App --> Rows
    Rows --> Desktop["Existing desktop Usage reads"]
    Rows --> Phone["Existing phone Context read"]
```

`oc_usage_neon` remains the one meter. Its native owner reserves an hour before invoking the official CLI. All callers,
accounts, refreshes and failures share that persistent reservation. No caller reads native credentials, calls a private
backend directly or switches authentication. Native help exposes no non-active quota selector.

The quota command reuses `claude_headless.antigravity.CLI`, the native host's canonical absolute executable,
so a service PATH without `~/.local/bin` still works. A missing executable is named in the saved failure
without retaining command output; the reserved hour and prior observations remain intact. New CLI and
posture subprocesses load current checkout code. The App imports the reader in process, so an already
running App needs its ordinary guarded restart to load a changed reader; no keeper restart is needed
for its fresh posture subprocess.

The native quota result may not identify its login. An explicit operator declaration, recorded after Dan signs in manually,
can attribute subsequent readings; it is not native identity verification. Earlier unattributed observations are not assigned
retroactively. The existing subscription registry owns labels, optional public identity references and the declaration.
Cached observations are measurement data, not a parallel account inventory. `project_neon_reading` preserves original clocks
and historical windows while clearing current figures after a recorded reset.

The pooled token estimate stays a separate diagnostic. Named account observations replace it in family capacity arithmetic;
unknown accounts add no room, and unknown burn is null rather than zero. Sampled Neon rows do not add another copy to live
posture or import today's evidence into a historical posture view.

`NeonUsage` supplies the batch read and public projection, not another cache lifecycle. `ReadingCache` still owns locking,
refresh scheduling and one in-flight read. Named Claude and default App responses share that batch. Both devices reuse
their existing usage requests and one read-only renderer; no new route, browser poll or account-switch engine exists.
