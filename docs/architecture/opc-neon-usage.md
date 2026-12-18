# Neon usage: live `agy usage --json` meter, `usage_db_neon`, `neon_gate`, and atomic enrollment

**Beacon tag:** `opc-neon-usage` (pure decoder `scripts/agy_records.py` carries `opc-v2-reader`, `opc-usage-store`; `scripts/usage_db_neon.py` carries `opc-basic`, `opc-stores`, `opc-usage-store`).
**Related diagrams:** [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [usage store](opc-usage-store.md) (`opc-usage-store`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [Neon host](opc-neon-host.md) (`opc-neon-host`).
**Status:** Replaced whole against `origin/main` `0b985ccb7` (tree `38b50182971ef8c24e1a79b3915c8e1ac4348424`) source (`scripts/oc_usage_neon.py`, `scripts/oc_usage.py`, `scripts/oc_subscriptions.py`, `scripts/oc_neon_switch.py`, `scripts/engine/neon_gate/{schema,store}.py`, `scripts/usage_db_neon.py`, `scripts/usage_db_quota.py`, `scripts/agy_records.py`, `scripts/model_catalog.py`; Unit 6 LOCK `[ap:HC042L]`, Unit 9 LOCK `[ap:NDZTU4]`, `9r-a`, F1+F3 LOCK `[ap:8F4HCI]`, and `[ap:AOSNVP]` Item 1A applied). Documents exact current Before ground truth ahead of `[ap:1QSDVF]` (correcting the stale `read_conversation()` usage claim; proposed repair not drawn).

Neon usage keeps strictly first-class reads: the live `agy usage --json` meter read on demand through Unit 3's host `antigravity(operation='quota_read')` owner (`scripts/oc_usage_neon.py` `_native_command` via `oc_agy.call`, never invoking `agy` directly from callers), per-answer `PLANNER_RESPONSE`/`CHECKPOINT` token counts ingested into `usage.sqlite` by `scripts/usage_db_neon.py` (`ingest_neon` -> `_read_incremental_neon`) from Room-recorded `sessions.transcript_path` via `agy_records.read_transcript()` plus its own private `_verify_step_before_offset()` and `_read_chunk_from()` chunk reader (not `agy_records.read_conversation()`), and the explicit `neon_gate` start gate in `engine.sqlite3`. Every synthetic projection, calibration curve, host-DB probe, and scalar cache file is deleted whole.

## 1. Live meter, per-answer ledger ingest, atomic enrollment, and `neon_gate` (`0b985ccb7`)

```mermaid
flowchart TB
    subgraph LIVE["On-Demand Live Meter (CLI &amp; Manager App via Host quota_read)"]
        REQ["Callers: oc.sh usage (neon_accounts_usage) · oc.sh posture · usage_db sample · Manager App<br/>(direct stateless read at act · active login queried at most once · signed-out rows not_known ·<br/>zero background cache · zero read-time renewal · zero calibration)"]
        HOST_Q["Unit 3 host: antigravity(operation='quota_read')<br/>via scripts/oc_usage_neon.py (_native_command -&gt; oc_agy.call, parse_native_quota)<br/>refuses QuotaGateClosedError / HostUnavailableError without starting agy;<br/>surfaces typed google.rpc.ErrorInfo(VALIDATION_REQUIRED) as ValidationRequiredError"]
        AGY_CLI["agy usage --json (run solely by host quota_read)<br/>returns current Gemini Models 5h &amp; weekly quota + reset facts as reported by Antigravity"]
        ENROLL["oc_subscriptions.enroll (R16)<br/>atomic write under registry directory-inode fcntl.flock<br/>+ oc.sh neon_switch (explicit gate / drain / account switch)"]
    end

    subgraph LEDGER["Per-Answer Usage Ingest · scripts/usage_db_neon.py (Before · 0b985ccb7)"]
        SPOOL["Room-recorded sessions.transcript_path (transcript_full.jsonl)<br/>written by Runtime._handle_hook CAS; read via Room.session(sid, live=False)<br/>under ingest_sessions (dev, ino, byte_offset, last_step_index)<br/>(zero brain scan · zero ACP-log regex · zero env override)"]
        RAW["scripts/agy_records.py::read_transcript(path)<br/>raw file-order JSONL tuples (offset, end, line_sha256, row)<br/>(usage_db_neon does NOT call agy_records.read_conversation())"]
        INC["scripts/usage_db_neon.py::_read_incremental_neon() + private chunk helpers<br/>initial full read: read_transcript() + strict step &lt;= last_step (Check #3)<br/>same-file delta: _verify_step_before_offset() (assumes last physical line == last_step_index)<br/>+ private _read_chunk_from() (60-line JSONL reader + Check #2) + boundary Check #4<br/>replaced-file fallback: read_transcript(), unvalidated raw slice after old_step or EOF warn"]
        EXT["scripts/usage_db_neon.py::_extract_neon_call()<br/>validates PLANNER_RESPONSE/MODEL via model_catalog.neon_transcript_models();<br/>keeps CHECKPOINT/SYSTEM rows distinct with null model"]
        UDB[("usage.sqlite<br/>calls + ingest_sessions (dev, ino, byte_offset, last_step_index)<br/>(K1 honest limit: Antigravity exposes no per-program<br/>billed-credit breakdown; never projected or calibrated)")]
    end

    subgraph GATE["Neon Start Gate · engine.sqlite3 (neon_gate module, F3)"]
        OP["I-3 operator act (role:primary / role:allocator)<br/>writes neon_gate singleton row id=1 via set_gate version CAS"]
        NG[("engine.sqlite3 · neon_gate<br/>sole decider: Neon start act via require_open (X1 F3)<br/>display readers: Room.neon_gate · Runtime.neon_gate · Runtime.health")]
    end

    REQ --> HOST_Q --> AGY_CLI
    ENROLL --> REQ
    SPOOL --> RAW --> INC
    SPOOL -. "same-file seek/readline<br/>(_verify_step_before_offset + _read_chunk_from)" .-> INC
    INC --> EXT --> UDB
    OP --> NG
```

## 2. Current Before ingest baseline, deleted projections, and honest limit (`0b985ccb7`)

- **Current Before usage ingest route and defects:** `scripts/usage_db_neon.py::ingest_neon` delegates file reading to `_read_incremental_neon`, which calls `agy_records.read_transcript()` only on initial full reads and replaced-file fallbacks and runs its own private `_verify_step_before_offset()` (`:112–136`) and `_read_chunk_from()` (`:139–198`) on same-file incremental chunks — never `agy_records.read_conversation()`. Three local strict `step <= last_step` -> `AgyReadError(code='step_order_invalid')` checks (`_read_chunk_from` `:181–195`, `_read_incremental_neon` `:225–238` and `:254–259`) duplicate `agy_records.read_conversation()` (`:601–618`); completion-ordered parallel `("GENERIC", "MODEL")` tool steps trip strict ordering or cause `_verify_step_before_offset()` to misclassify the file as replaced, while the replaced-file branch (`:263–277`) skips step-order validation and slices raw `all_rows` after the first `step_index == old_step`.
- **Deleted whole:** `NATIVE_STATE`, `HOST_DB` (`host.sqlite3` reads from usage/meter code), `project_neon_reading`, `calibrate_reading`, `parse_neon` / `_calibration`, `oc_neon_statusline.py`, `neon-native-scalars.json`, `oc_usage_neon.read_calls` / `wake_run` / `read_history` call path, and `host.sqlite3` `meta` key `lifecycle.neon_gate` (moved to `engine.sqlite3` `neon_gate`). (`ValidationRequiredError` stays live in `scripts/oc_usage_neon.py` for typed `google.rpc.ErrorInfo(reason='VALIDATION_REQUIRED')` responses.)
- **Honest limit (`K1`):** live `agy usage --json` answers current account quota and `usage_db_neon.py` records per-answer token counts from `transcript_full.jsonl`; per-program billed-credit attribution is not synthesized where the engine does not report it.
