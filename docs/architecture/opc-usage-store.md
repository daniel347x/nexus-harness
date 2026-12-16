# Usage ledger (`usage.sqlite`): v7 ingest, `Room.refusals` & `proxy_exchanges`, order-closed fold, and systemd units

**Beacon tag:** `opc-usage-store`.
**Related diagrams:** [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [stores and retention](opc-stores.md) (`opc-stores`), [tripwire](opc-tripwire.md) (`opc-tripwire`).
**Status:** Reconciled against joined `346e1db56` source (`scripts/oc_usage_db.py` v7 `df1e2a3e0`, `scripts/usage_db_{turns,claude,neon,login,refusals,horizon,report,store}.py`, `scripts/engine/refusals/{schema,store}.py`, `scripts/engine/proxy/{schema,store}.py`, `scripts/{claude,opencode,agy}_records.py`, `config/field_ownership.toml`). Consumer-pending for `10d`: `A3`/`A4` provider adapter cleanup.

`usage.sqlite` aggregates billed and observed token, cost, login-observation, and refusal analytics across all three engines from their own first-class records and `engine.sqlite3` (`Room`). Local start/admission/dispatch refusals arrive from F4 `refusals_events` (kept under O27 #9 with 30-day bounded retention), and upstream proxied refusals plus ChatGPT wire attribution arrive from H3 `proxy_exchanges`. Every folder scan, legacy host-receipt side read, per-call non-ChatGPT login-note JSONL reader (`[ap:HAOAN5]`), and unbounded fold tracking table is gone.

## 1. Units, first-class ingestors, order-closed fold, and readers

```mermaid
flowchart TB
    subgraph UNITS["Three Systemd Units · config/field_ownership.toml (Dan [ap:ERSQ0A])"]
        U_BLD["usage-db-build.{service,timer} (pause-class; ZERO ExecStartPre= check-unit)<br/>literal deadline + ExecStopPost= · job:usage-db-build (acts 1 & 2)<br/>runs oc_usage_db build (v7) -> oc_meter_check -> daily retention & VACUUM"]
        U_SMP["usage-db-sample.{service,timer} (run-class; ExecStartPre= oc.sh tripwire check-unit)<br/>literal deadline + ExecStopPost= · job:usage-db-sample (act 1)"]
        U_BAK["usage-db-backup.{service,timer} (pause-class)<br/>job:usage-db-backup (act 1) · compressed copy to Manager Library"]
    end

    subgraph SOURCES["First-Class Sources (Zero Folder Scans · Zero Side JSONL)"]
        ROOM["Room (I-4, engine.sqlite3)<br/>Room.sessions_born · own unsettled set ·<br/>Room.proxy_exchanges / proxy_exchanges_by_account (H3 proxy_exchanges) ·<br/>keyset-paged Room.refusals(since_id, limit=200) (F4 O27 #9 refusals_events)"]
        CL_SRC["Claude: sessions.transcript_path -> scripts/claude_records.py<br/>(read_records · merge_answer · queued_delivery)"]
        OC_SRC["OpenCode: scripts/opencode_records.py<br/>(read_usage_delta · fork-filtered incremental accounting +<br/>O(1) fold_anchor_id · OpenCode message API)"]
        AG_SRC["Antigravity (Neon): transcript_full.jsonl -> scripts/agy_records.py<br/>(per-answer token counts via usage_db_neon.py)"]
        CAT["Direct load_catalog exact-id pricing<br/>(zero snapshot TTL · zero memo · zero -fast strip)"]
    end

    subgraph LEDGER["usage.sqlite · v7 Ingest, Order-Closed Fold & Readers"]
        ING_T["usage_db_turns.py · usage_db_claude.py · usage_db_neon.py<br/>usage_db_login.py (chatgpt_login_observations from R11 proxy_exchanges + OpenCode API)<br/>usage_db_refusals.py (local Room.refusals cursor refusals:last_id +<br/>upstream Room.proxy_exchanges statuses 401/402/403/429/502/503/529)"]
        FOLD["usage_db_horizon.fold<br/>order-closed fold with O(1) per-session fold_anchor_id<br/>(rows folded ONLY after engine's own finality fact;<br/>zero folded_rows table · zero time-ordered fold mark)"]
        DB[("usage.sqlite<br/>calls · refusals · chatgpt_login_observations ·<br/>samples · folded summaries")]
        READ["Read-only consumers:<br/>oc.sh usage_db report | pace (display-only) | speed | rates | query<br/>oc.sh usage · Manager App analytics (9h pending 10d) · oc_meter_check"]
    end

    U_BLD --> ING_T
    U_SMP --> DB
    U_BAK -. "Library copy" .-> DB
    ROOM --> ING_T
    CL_SRC --> ING_T
    OC_SRC --> ING_T
    AG_SRC --> ING_T
    CAT --> ING_T
    ING_T --> FOLD --> DB --> READ
```

## 2. Retention and removed side inputs (`[ap:HAOAN5]`, O27 #9, H3)

- **30-day local refusal retention (`scripts/engine/refusals/store.py`):** `refusals_events` uses `INTEGER PRIMARY KEY AUTOINCREMENT` so `usage_db_refusals.py`'s `refusals:last_id` keyset cursor stays monotonic across `job:oc-engine-retention` `prune_refusals` bounded deletes (`<= 500` rows per step).
- **Removed per-call non-ChatGPT login-note JSONL (`[ap:HAOAN5]` Item 6b):** removed from `oc_usage_db.py`, `usage_db_sources.py`, and `usage_db_report.py`; ChatGPT login attribution reads H3 `proxy_exchanges` and OpenCode's message API via `usage_db_login.py`.
- **Removed side logs & caches:** `call-timings.jsonl`, `usage_db_turns.host_receipts`, `attach_pace` / `OC_USAGE_PACE`, `GUARD_JOURNAL`, `_SeriesMemo`, `tap_observations` effort inference, legacy Neon history-reader path, `usage_db_login.record_sampled_login_success`, and Claude `~/.claude/projects/*` folder scans (`A3`/`A4` provider meter cleanup pending `10d`).
