# Usage ledger (`usage.sqlite`): ingest, order-closed fold, exact-id pricing, and systemd units

**Beacon tag:** `opc-usage-store`.
**Related diagrams:** [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [stores and retention](opc-stores.md) (`opc-stores`), [tripwire](opc-tripwire.md) (`opc-tripwire`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 9 LOCK `[ap:NDZTU4]` (`U9-P8`), F1+F3 LOCK `[ap:8F4HCI]`, Unit 6 LOCK `[ap:HC042L]`, and Dan `[ap:HAOAN5]`/`[ap:IKW9NE]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

`usage.sqlite` aggregates billed and observed token/cost/refusal analytics across all three engines from their own first-class records and `engine.sqlite3` (`Room`). Every folder scan, legacy host-receipt side read, per-call login-note JSONL reader, and unbounded fold tracking table is deleted whole.

## 1. Units, first-class ingestors, order-closed fold, and readers

```mermaid
flowchart TB
    subgraph UNITS["Two Systemd Units · Tripwire ONE Registry (Dan [ap:ERSQ0A])"]
        U_BLD["usage-db-build.{service,timer} (pause-class; ZERO ExecStartPre= check-unit)<br/>literal deadline + ExecStopPost= · job:usage-db-build (acts 1 & 2)<br/>runs oc_usage_db build -> writes N-5 gap fact -> oc_meter_check.after_build<br/>-> run_daily retention & VACUUM"]
        U_SMP["usage-db-sample.{service,timer} (run-class; ExecStartPre= oc.sh tripwire check-unit)<br/>literal deadline + ExecStopPost= · stays running during halt"]
    end

    subgraph SOURCES["First-Class Sources (Zero Folder Scans · Zero Side JSONL)"]
        ROOM["Room (I-4, engine.sqlite3)<br/>Room.sessions_born · own unsettled set ·<br/>proxy_exchanges (R11) · stored dispatch refusals"]
        CL_SRC["Claude: sessions.transcript_path -> scripts/claude_records.py<br/>(read_records · merge_answer · queued_delivery)"]
        OC_SRC["OpenCode: scripts/opencode_records.py<br/>(read_usage_delta · fork-filtered incremental accounting +<br/>retained turns/tool_calls + O(1) fold_anchor_id · provider.auth)"]
        AG_SRC["Antigravity (Neon): transcript_full.jsonl -> scripts/agy_records.py<br/>(per-answer token counts via usage_db_neon.py)"]
        CAT["Direct load_catalog exact-id pricing<br/>(zero snapshot TTL · zero memo · zero -fast strip)"]
    end

    subgraph LEDGER["usage.sqlite · Ingest, Order-Closed Fold & Readers"]
        ING_T["usage_db_turns.py · usage_db_claude.py · usage_db_neon.py<br/>usage_db_login.py (R11 proxy_exchanges + OpenCode provider.auth)<br/>usage_db_refusals.py (stored dispatch refusals)"]
        FOLD["usage_db_horizon.fold<br/>order-closed fold with O(1) per-session fold_anchor_id<br/>(rows folded ONLY after engine's own finality fact;<br/>zero folded_rows table · zero time-ordered fold mark)"]
        DB[("usage.sqlite<br/>turns · refusals · login_evidence ·<br/>samples · folded summaries")]
        READ["Read-only consumers:<br/>oc.sh usage_db report | query · oc.sh usage ·<br/>Manager App usage analytics · oc_meter_check"]
    end

    U_BLD --> ING_T
    U_SMP --> DB
    ROOM --> ING_T
    CL_SRC --> ING_T
    OC_SRC --> ING_T
    AG_SRC --> ING_T
    CAT --> ING_T
    ING_T --> FOLD --> DB --> READ
```

## 2. Deleted usage-store inputs and side files (`[ap:HAOAN5]`, Unit 9 LOCK)

- **Deleted per-call non-ChatGPT login-note JSONL (`[ap:HAOAN5]` Item 6b):** removed from `oc_usage_db.py`, `usage_db_sources.py`, and `usage_db_report.py`; ChatGPT attribution reads `R11` `proxy_exchanges` and OpenCode `provider.auth` directly via `usage_db_login.py`.
- **Deleted side logs & caches:** `call-timings.jsonl`, `usage_db_turns.host_receipts`, `attach_pace` / `OC_USAGE_PACE`, `GUARD_JOURNAL`, `_SeriesMemo`, `tap_observations` effort inference, legacy `oc_usage_neon.read_history` path, `usage_db_login.record_sampled_login_success`, and Claude `~/.claude/projects/*` folder scans.
