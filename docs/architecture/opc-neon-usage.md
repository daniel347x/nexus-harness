# Neon usage: live `agy usage --json` meter, `usage_db_neon`, `neon_gate`, and atomic enrollment

**Beacon tag:** `opc-neon-usage` (pure decoder `scripts/agy_records.py` cross-tagged `opc-v2-reader`, `opc-usage-store`).
**Related diagrams:** [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [usage store](opc-usage-store.md) (`opc-usage-store`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [Neon host](opc-neon-host.md) (`opc-neon-host`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 6 LOCK `[ap:HC042L]`, Unit 9 LOCK `[ap:NDZTU4]`, `9r-a` (`scripts/agy_records.py` built), and F1+F3 LOCK `[ap:8F4HCI]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

Neon usage keeps strictly first-class reads: the live `agy usage --json` meter read on demand through Unit 3's host `antigravity(operation='quota_read')` owner (`scripts/oc_usage_neon.py` `_native_command` via `oc_agy.call`, never invoking `agy` directly from callers), per-answer token counts extracted from `transcript_full.jsonl` via pure `scripts/agy_records.py`, and the explicit `neon_gate` start gate in `engine.sqlite3`. Every synthetic projection, calibration curve, host-DB probe, and scalar cache file is deleted whole.

## 1. Live meter, per-answer ledger ingest, atomic enrollment, and `neon_gate`

```mermaid
flowchart TB
    subgraph LIVE["On-Demand Live Meter (CLI & Manager App via Host quota_read)"]
        REQ["Callers: oc.sh usage · oc.sh posture · Manager App<br/>(zero background cache · zero read-time renewal · zero calibration)"]
        HOST_Q["Unit 3 host: antigravity(operation='quota_read')<br/>via scripts/oc_usage_neon.py (_native_command -> oc_agy.call)<br/>refuses QuotaGateClosedError / HostUnavailableError without starting agy;<br/>surfaces typed ErrorInfo as ValidationRequiredError"]
        AGY_CLI["agy usage --json (run solely by host quota_read)<br/>returns current quota & reset facts as reported by Antigravity"]
        ENROLL["oc_subscriptions.enroll (R16)<br/>atomic write under registry directory lock<br/>+ oc.sh neon_switch (explicit account switch)"]
    end

    subgraph LEDGER["Per-Answer Usage Ingest · scripts/usage_db_neon.py (Unit 9)"]
        SPOOL["Recorded transcript_full.jsonl path<br/>(zero brain scan · zero ACP-log regex · zero env override)"]
        DEC["scripts/agy_records.py (Unit 9 9r-a · pure decoder)<br/>read_conversation() -> per-answer token counts"]
        UDB[("usage.sqlite<br/>per-answer Neon counts<br/>(K1 honest limit: Antigravity exposes no per-program<br/>billed-credit breakdown; never projected or calibrated)")]
    end

    subgraph GATE["Neon Start Gate · engine.sqlite3 (neon_gate module, F3)"]
        OP["I-3 operator act (role:primary / role:allocator)<br/>writes neon_gate row"]
        NG[("engine.sqlite3 · neon_gate<br/>sole decider: Neon start act (X1 F3)<br/>display reader: Room.neon_gate / neon_gate status")]
    end

    REQ --> HOST_Q --> AGY_CLI
    ENROLL --> REQ
    SPOOL --> DEC --> UDB
    OP --> NG
```

## 2. Deleted projections, calibrations, and private stores

- **Deleted whole:** `NATIVE_STATE`, `HOST_DB` (`host.sqlite3` reads from usage/meter code), `project_neon_reading`, `calibrate_reading`, `parse_neon` / `_calibration`, `oc_neon_statusline.py`, `neon-native-scalars.json`, `oc_usage_neon.read_calls` / `wake_run` / `read_history` call path, and `host.sqlite3` `meta` key `lifecycle.neon_gate` (moved to `engine.sqlite3` `neon_gate`). (`ValidationRequiredError` stays live in `scripts/oc_usage_neon.py` for typed `google.rpc.ErrorInfo(reason='VALIDATION_REQUIRED')` responses.)
- **Honest limit (`K1`):** live `agy usage --json` answers current account quota and `usage_db_neon.py` records per-answer token counts from `transcript_full.jsonl`; per-program billed-credit attribution is not synthesized where the engine does not report it.
