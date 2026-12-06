# Neon usage: local meter, account registry and App projection

Beacon topic: `opc-neon-usage`. Ground truth at `f082794c`, before the account-aware display build.

```mermaid
flowchart TD
    Host["Host agy_records: execution, source and invocation metadata"]
    Files["Exact hook-recorded native transcript files"]
    History["oc_usage_neon.read_history / read_calls: deduplicated token scalars"]
    Hand["Hand-imported Gemini Models reading: original observation clock"]
    Estimate["parse_neon / _read_neon: one pooled, account-unknown estimate"]
    Posture["oc_posture.neon_logins / build_posture: estimated family band"]
    Registry["oc_subscriptions: existing private account registry and adapters"]
    Usage["oc.sh usage: raw readings and normalized subscriptions"]
    Sample["Existing five-minute quota sampler: usage_db_quota"]
    App["UsageReadings.snapshot / GET /api/usage"]
    Desktop["Desktop Usage account widgets"]
    Phone["Phone Context / phoneReadUsage"]
    Host --> History
    Files --> History
    History --> Estimate
    Hand --> Estimate
    Estimate --> Posture
    Registry --> Usage
    Usage --> Sample
    App --> Desktop
    App --> Phone
    Estimate -. "Missing enrollment and display connection" .-> Registry
    Registry -. "No Neon projection today" .-> App
```

The existing meter reads local scalar evidence only. It never invokes `agy usage`, reads credentials or calls quota endpoints.
Its one calibration fits allowances from all retained host calls and one hand reading. The host records a plan tier but no
account identity. Manual account switches therefore pool history; the percentage is not one known account's remaining quota.

The existing subscription registry owns account enrollment, adapter capabilities and normalized readings. Neon is registered
only in the low-level reader table with `registry_only=True`, so ordinary usage, quota sampling and the App omit it.
Posture calls the meter separately and labels its only login `host (unknown identity)`.

The App already has a bounded asynchronous cache and one `/api/usage` response. Desktop account widgets and phone Context
consume that response. There is no need for another quota endpoint, polling schedule, account inventory or switch engine.
