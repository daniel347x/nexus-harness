# Neon usage: live `agy usage --json` meter, `usage_db_neon` (`[ap:1QSDVF]` rev 2), `neon_gate`, and atomic enrollment

**Beacon tag:** `opc-neon-usage` (pure decoder `scripts/agy_records.py` carries `opc-v2-reader`, `opc-usage-store`, `opc-history`, `opc-engine-stores`; `scripts/usage_db_neon.py` carries `opc-basic`, `opc-stores`, `opc-usage-store`).
**Related diagrams:** [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [usage store](opc-usage-store.md) (`opc-usage-store`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [Neon host](opc-neon-host.md) (`opc-neon-host`).
**Status:** Replaced whole on `d2/followup-decoder-r2-build` (from `origin/main` `0666d02d1`, tree `bd5e43ef88a37616ae03d97631fa790bcdcc0798`) applying `[ap:1QSDVF]` revision 2 (cleared by veto `[ap:361JUC]` and Tower `[ap:SX1HW2]`): `scripts/agy_records.py::read_transcript_delta`, `scripts/usage_db_neon.py::ingest_neon`, and `scripts/oc_usage_db.py::build._final_read`, while preserving Unit 6 LOCK `[ap:HC042L]`, Unit 9 LOCK `[ap:NDZTU4]`, `9r-a`, F1+F3 LOCK `[ap:8F4HCI]`, and `[ap:AOSNVP]` Item 1A.

Neon usage keeps strictly first-class reads: the live `agy usage --json` meter read on demand through Unit 3's host `antigravity(operation='quota_read')` owner (`scripts/oc_usage_neon.py` `_native_command` via `oc_agy.call`, never invoking `agy` directly from callers), per-answer `PLANNER_RESPONSE`/`CHECKPOINT` token counts ingested into `usage.sqlite` by `scripts/usage_db_neon.py::ingest_neon` directly through `scripts/agy_records.py::read_transcript_delta()` from Room-recorded `sessions.transcript_path`, target-specific final-read error/unavailable propagation in `scripts/oc_usage_db.py::build._final_read` before existing `settle_sessions` settlement, and the explicit `neon_gate` start gate in `engine.sqlite3`. Every synthetic projection, calibration curve, host-DB probe, scalar cache file, and usage-local JSONL reader is deleted whole.

## 1. Live meter, single-owner delta ledger ingest (`[ap:1QSDVF]` rev 2), atomic enrollment, and `neon_gate`

```mermaid
flowchart TB
    subgraph LIVE["On-Demand Live Meter (CLI &amp; Manager App via Host quota_read)"]
        REQ["Callers: oc.sh usage (neon_accounts_usage) · oc.sh posture · usage_db sample · Manager App<br/>(direct stateless read at act · active login queried at most once · signed-out rows not_known ·<br/>zero background cache · zero read-time renewal · zero calibration)"]
        HOST_Q["Unit 3 host: antigravity(operation='quota_read')<br/>via scripts/oc_usage_neon.py (_native_command -&gt; oc_agy.call, parse_native_quota)<br/>refuses QuotaGateClosedError / HostUnavailableError without starting agy;<br/>surfaces typed google.rpc.ErrorInfo(VALIDATION_REQUIRED) as ValidationRequiredError"]
        AGY_CLI["agy usage --json (run solely by host quota_read)<br/>returns current Gemini Models 5h &amp; weekly quota + reset facts as reported by Antigravity"]
        ENROLL["oc_subscriptions.enroll (R16)<br/>atomic write under registry directory-inode fcntl.flock<br/>+ oc.sh neon_switch (explicit gate / drain / account switch)"]
    end

    subgraph LEDGER["Per-Answer Usage Ingest · Sole Delta Owner (After · [ap:1QSDVF] rev 2)"]
        SPOOL["Room-recorded sessions.transcript_path (transcript_full.jsonl)<br/>written by Runtime._handle_hook CAS; read via Room.session(sid, live=False)<br/>under ingest_sessions (dev, ino, byte_offset, last_step_index)<br/>(zero brain scan · zero ACP-log regex · zero env override)"]
        DELTA["scripts/agy_records.py::read_transcript_delta() (SOLE raw/order/resume owner)<br/>one opened descriptor for fstat (dev, ino), carry-preserving reverse context<br/>(_resume_anchor_before_offset back to preceding non-tool row), and forward _order_entries()<br/>same-file emits physical off &gt;= saved_byte_offset (enters legal Before fences &amp;<br/>new completed marks without reset or folded-planner replay; retains held old marks);<br/>replacement validates full file and anchors by containing unit or visible EOF warning"]
        EXT["scripts/usage_db_neon.py::ingest_neon() -&gt; _extract_neon_call()<br/>direct read_transcript_delta() call (private chunk readers &amp; 3 local checks deleted)<br/>validates PLANNER_RESPONSE/MODEL via model_catalog.neon_transcript_models();<br/>keeps CHECKPOINT/SYSTEM distinct with null model; commits calls + 4 mark columns atomically"]
        FIN["scripts/oc_usage_db.py::build._final_read -&gt; usage_db_sources.settle_sessions()<br/>inspects returned ingest_neon receipt for exact target _sid in errors/unavailable<br/>and raises RuntimeError into existing exception-before-settlement path;<br/>other targets' errors never veto a healthy target; held generic-only suffix adds no veto"]
        UDB[("usage.sqlite<br/>calls + ingest_sessions (dev, ino, byte_offset, last_step_index)<br/>(K1 honest limit: Antigravity exposes no per-program<br/>billed-credit breakdown; never projected or calibrated)")]
    end

    subgraph GATE["Neon Start Gate · engine.sqlite3 (neon_gate module, F3)"]
        OP["I-3 operator act (role:primary / role:allocator)<br/>writes neon_gate singleton row id=1 via set_gate version CAS"]
        APP["Dan door plus attested app:oc-manager-app<br/>act open_neon_gate"]
        LOGIN["status observed and used<br/>before Store.write opens"]
        WRITE["set_gate write<br/>open_sessions, then CAS<br/>status is not called here"]
        NG[("engine.sqlite3 · neon_gate<br/>sole decider: Neon start act via require_open (X1 F3)<br/>display readers: Room.neon_gate · Runtime.neon_gate · Runtime.health")]
    end

    REQ --> HOST_Q --> AGY_CLI
    ENROLL --> REQ
    SPOOL --> DELTA --> EXT --> UDB
    EXT --> FIN --> UDB
    OP --> WRITE
    APP --> LOGIN --> WRITE --> NG
```

## 2. Single-owner delta contract, deleted readers/projections, and explicit tolerated limits

- **Single-owner usage ingest route (`[ap:1QSDVF]` rev 2):** `scripts/usage_db_neon.py::ingest_neon` deletes `_verify_step_before_offset`, `_read_chunk_from`, `_read_incremental_neon`, all three duplicated `step_order_invalid` loops, raw replacement slicing, and unused `json`/`os`/`stat` imports, calling `agy_records.read_transcript_delta()` directly. Legal Before four-column physical fences (`(dev, ino, end(225), 225)` inside an unclosed parallel `GENERIC/MODEL` suffix) and new completed-unit marks share one universal native-context entry without any schema change, version flag, reset tool, or re-admission of folded planner history. `scripts/oc_usage_db.py::build._final_read` checks the target session's actual `errors`/`unavailable` receipt so real final-read failures leave the session unsettled through existing `settle_sessions` handling, while other sessions' errors do not block a healthy target and canonical `Room.purge == 'purged'` settlement stays unchanged.
- **Deleted whole:** `NATIVE_STATE`, `HOST_DB` (`host.sqlite3` reads from usage/meter code), `project_neon_reading`, `calibrate_reading`, `parse_neon` / `_calibration`, `oc_neon_statusline.py`, `neon-native-scalars.json`, `oc_usage_neon.read_calls` / `wake_run` / `read_history` call path, `host.sqlite3` `meta` key `lifecycle.neon_gate` (moved to `engine.sqlite3` `neon_gate`), and `usage_db_neon.py`'s private `_verify_step_before_offset` / `_read_chunk_from` / `_read_incremental_neon` reader stack. (`ValidationRequiredError` stays live in `scripts/oc_usage_neon.py` for typed `google.rpc.ErrorInfo(reason='VALIDATION_REQUIRED')` responses.)
- **Honest limits (`K1` & Tower `[ap:SX1HW2]`):**
  - Live `agy usage --json` answers current account quota and `usage_db_neon.py` records per-answer token counts from `transcript_full.jsonl`; per-program billed-credit attribution is not synthesized where the engine does not report it.
  - **Tolerated (`[ap:SX1HW2]`):** an uncheckpointed complete final `PLANNER_RESPONSE`/`CHECKPOINT` record without a trailing newline can be skipped by complete-line delta reading and settled (native occurrence remains `not known`); unmatched file replacement retains its visible `file_replaced_reanchored_at_eof` EOF anchor without reconstructing skipped history; context work is proportional to actual trailing `GENERIC/MODEL` suffix plus new bytes (not a fixed cap or constant-cost promise).
