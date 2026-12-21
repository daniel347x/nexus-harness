# Usage truth: requested choice, active login and quota readings

**Beacon tags spanned:** `opc-provider-billing`, `opc-usage-store`, `opc-neon-usage`, `opc-pane`, `opc-app-surface`, `opc-claude-seats`, `opc-claude-host-sessions`.
**Related diagrams:** [provider policy and billing](opc-provider-billing.md), [usage store](opc-usage-store.md), [Neon usage](opc-neon-usage.md), [App surface](opc-app-surface.md), [Claude seats](opc-claude-seats.md), [Claude host sessions](opc-claude-host-sessions.md).
**Status:** after architecture for usage truth revision 5, built by WO1 `dce6189a3` and WO2 `14909f939`, merged at `ecdfb30dc` on main `d3cfefa43`. Integration tidies accompany this document; no live activation is claimed.

The subscription-reading owner supplies one reply to the CLI and every App quota surface. Usage-only
composition omits engine diagnostics that the reply does not expose; selected account adapters still
read their required live active-login facts. The snapshot interface retains engine diagnostics by
default. The saved-reading owner supplies every newest saved reading, preserving both clocks.
Requested choices and active logins remain separate facts; call ingestion produces no payer attribution.

```mermaid
flowchart TB
    subgraph REQ["1 · Requested model and effort per session"]
        W_START["sessions.start / next_generation / OpenCode switch acts (unchanged)"]
        W_EFF["host IPC apply_effort -> run_control status success<br/>-> sessions.record_requested_effort (generation CAS)"]
        SESS[("sessions: requested_model · effort")]
        CLASSIFY["classify_sessions: sole writer of ledger session model<br/>(requested_model) and thinking_level (Room effort)"]
        INGEST["ingest_opencode / ingest_claude / ingest_neon:<br/>no billing keys; no session model or provider"]
    end
    subgraph LOGIN["2 · Active login (unchanged owners, one matcher)"]
        ACT["Room.login_selection · antigravity.login_account -> _active_neon ·<br/>/api/integration index 0 -> _active_chatgpt"]
    end
    subgraph QUOTA["3 · Quota"]
        SNAP["oc_subscriptions.snapshot (live normalized readings)"]
        SAMPLE["usage_db_quota.sample(snapshot=...) from build and sample command<br/>account = registry id · observed_at kept · signed-out skipped"]
        QR[("quota_readings + quota_samples (unchanged schema)")]
        SAVED["usage_db_quota.saved_readings(db, ids, until)<br/>newest by last sample · both clocks · SavedReadingsError"]
        READ["oc_subscriptions.readings: selected live accounts; saved when not ok; saved_error<br/>no discarded engine-diagnostic fan-out"]
        PACE["display_pace (usage_db pace)"]
    end
    subgraph SURF["4 · Surfaces"]
        CLI["oc.sh usage (--json = the reply; table and verbose render it)"]
        ROUTE["GET /api/usage (none | provider | account) -> oc.sh usage --json child"]
        B["sessions-quota.js · account-switch.js (Claude, Neon pop-up) · app.js Neon chip ·<br/>chatgpt-accounts.js · m.js context and chips"]
        TOK["Tokens: model bars from calls · series by observed_at ·<br/>pills = meters + enrolled accounts with a saved reading · now and Claude weeks from saved_readings"]
    end
    W_START --> SESS
    W_EFF --> SESS
    SESS --> CLASSIFY
    ACT --> SNAP --> SAMPLE --> QR --> SAVED
    SNAP --> READ
    SAVED --> READ --> CLI --> ROUTE --> B
    SAVED --> PACE
    QR --> TOK
    SAVED --> TOK
```

Retired edges: call ingest → `billing_account`; meter account gaps; `oc_usage`'s own multi-account assemblers → `oc.sh usage`; `/api/chatgpt/usage`; direct newest-row queries in `display_pace` and `pane_tokens`.
