# Usage ledger (`usage.sqlite`): schema, ingest, turns, fold, and readers

**Beacon tag:** `opc-usage-store`. Related tags: `opc-stores` ([diagram](opc-stores.md)),
`opc-provider-billing` ([diagram](opc-provider-billing.md)),
`opc-proxy-plugins` ([diagram](opc-proxy-plugins.md)),
`opc-allocator` ([diagram](opc-allocator.md)), `opc-data-map` ([diagram](opc-data-map.md)),
`opc-neon-usage` ([diagram](opc-neon-usage.md)).

**Scope:** current ground truth at `origin/main @6a25bb7b` for `~/.local/state/opencode-companion/usage.sqlite`:
its connection and locking model, schema and views, every ingest pass (`oc_usage_db.build` and
`usage_db_quota.sample`), the 30-day detail / 45-day quota horizon fold, turn and tool-call
classification (`usage_db_turns.py`, `usage_db_tooltime_tt04/05.yaml`, `oc_telemetry.py`), and all
report and Manager App readers. `usage.sqlite` is a companion store outside `engine.sqlite3`.

## 1. Ingest pipeline, schema, locking, and readers today

```mermaid
flowchart LR
    subgraph Sources["Read-Only Upstream Sources"]
        OCDB[("opencode.db<br/>(?mode=ro · 30 s)")]
        HDB[("claude-headless/host.sqlite3<br/>(?mode=ro · 30 s · json_extract body)<br/>+ ~/.claude/projects/*.jsonl + call-timing/")]
        TAPF[("openai-usage-YYYY-MM-DD.jsonl<br/>(proxy stream_observation tap)")]
        BILLF[("billing-identity/YYYY-MM-DD.jsonl<br/>(billing-identity.ts plugin)")]
        REFF[("requests.jsonl + seat-refusals.jsonl<br/>(proxy log + Claude guard journal)")]
        METERS["oc.sh usage --json<br/>(5-min usage-db-sample.timer)"]
        YAML["usage_db_tooltime_tt04.yaml<br/>usage_db_tooltime_tt05.yaml (PyYAML)"]
    end

    subgraph Writers["Ledger Build & Quota Writers"]
        BLD["oc_usage_db.build (15-min timer)<br/>acquires usage_db_horizon.build_lock flock<br/>usage_db_store.connect (timeout=60, busy_timeout=60000)<br/>runs CREATE TABLE / DROP+CREATE VIEW on every open"]
        SRC["usage_db_sources.py<br/>ingest_opencode · classify_sessions<br/>(LIKE '%/agent-%', ;-packed attribution)<br/>ingest_tap (LIKE 'tap:%', state KV tap:*)<br/>ingest_billing (hardcoded BILLED_PROVIDERS)<br/>retire_tap_files (7d post-EOF)"]
        CLNEON["usage_db_claude.ingest_claude<br/>usage_db_neon.ingest_neon"]
        TRN["usage_db_turns.py<br/>ingest_turns · write_rows · reclass · backfill_turns<br/>host_receipts (json_extract $.stamp / $.recovery_id)<br/>wording_kind (prose regexes always active on unstamped)<br/>ToolClasses (PyYAML tt0.5)"]
        REFP["usage_db_refusals.ingest_refusals (SINGLE_ACCOUNT)<br/>usage_db_phases.stamp_phases<br/>usage_db_lines.label_lines<br/>usage_db_prices.seed_prices · price_calls"]
        QUOTA["usage_db_quota.py<br/>sample · import_history · import_reading<br/>_rows_from_reading (window string 'balance:*')<br/>_connect (busy_timeout=10000 if Path; 60000 via CLI)"]
        HOR["usage_db_horizon.fold (daily in build)<br/>30d detail -> daily (DAILY_KEYS)<br/>45d quota_readings edges -> incremental_vacuum"]
    end

    subgraph DB["usage.sqlite (WAL · synchronous=NORMAL)"]
        T1[("sessions · programs · calls<br/>(bare billing_account; metadata JSON;<br/>oc_usage_db:112 SQL zai/kimi backfill)")]
        T2[("quota_readings · quota_samples<br/>refusals · prices · session_lines<br/>session_rows_read · daily")]
        T3[("tap_observations · state (KV incl. tap:*)<br/>turns · tool_calls · turns_ingest_state · builds")]
        VIEWS["Views: usage_totals · usage_ledger_calls<br/>call_details · session_rows · refusal_details"]
    end

    subgraph Readers["CLI, Allocator, and App Readers Today"]
        CLI["oc_usage_db.main (report/rates/speed/pace/query)<br/>opens via write-capable connect() today<br/>(only horizon dry-run opens ?mode=ro 60 s)"]
        REP["usage_db_report.py<br/>make_report · make_rates · refusals_cut · make_speed_report<br/>quota_fits (ACCOUNT_PROVIDERS 6 only, RATE_METERS,<br/>window string slicing)"]
        POSR["oc_posture (?mode=ro 60 s) · allocator_status (?mode=ro)<br/>oc_view_usage (?mode=ro, json_extract $.launched_by)<br/>usage_db_quota.pace_report (window.startswith 'balance:')"]
        PT["transcription-pane/pane_tokens.py<br/>PaneTokens (?mode=ro 20 s · PRAGMA data_version cache)<br/>_burn · _gauges · compute<br/>(FAMILY_ORDER/ACCOUNT_ORDER/BURN_NAMES + window slicing)"]
        TEL["scripts/oc_telemetry.py<br/>path_kind · classify · test_side_of<br/>(hardcoded TEST_PATH_RX, SCRATCH_PATH_RX,<br/>PRODUCT_EXT_RX, SHELL_PATH_TOKEN_RX)"]
    end

    OCDB --> SRC & TRN & REFP
    HDB --> CLNEON & SRC & TRN
    TAPF --> SRC
    BILLF --> SRC
    REFF --> REFP
    YAML --> TRN
    METERS --> QUOTA
    BLD --> SRC & CLNEON & TRN & REFP & QUOTA & HOR
    SRC & CLNEON & REFP --> T1 & T2 & T3
    TRN --> T3
    QUOTA --> T2
    HOR --> T1 & T2
    T1 & T2 & T3 --> VIEWS
    VIEWS & T1 & T2 & T3 --> CLI --> REP
    VIEWS & T1 & T2 --> POSR & PT
    TEL -.->|"segments & classes"| TRN & REFP
```

## 2. Schema, locking, and current untyped seams

| Surface | Writer(s) | Reader(s) | Lock / busy timeout today | Untyped / string-slicing seams today |
|---|---|---|---|---|
| `sessions`, `programs` | `usage_db_sources.classify_sessions`, `upsert_session` | `usage_totals`, `call_details`, `usage_db_report`, `oc_view_usage`, `oc_posture`, `pane_tokens` | `build_lock` + `connect` (`timeout=60`, `busy_timeout=60000`) | `LIKE '%/agent-%'` subagent check (`usage_db_sources.py:437`), `;`-packed `attribution`, colon-prefixed `programs.id`, `json_extract(s.metadata,'$.launched_by')` (`oc_view_usage.py:91`) |
| `calls`, `daily` | `ingest_opencode`, `ingest_claude`, `ingest_neon`, `ingest_tap`, `ingest_billing`, `price_calls`, `stamp_phases`, `usage_db_horizon.fold` | `usage_totals`, `usage_ledger_calls`, `call_details`, `usage_db_report`, `oc_posture`, `pane_tokens`, `allocator_status` | `build_lock` + `connect` (60 s); `horizon` dry-run `?mode=ro` (60 s) | Bare `billing_account` (already `'go'`, `'main'`, `'personal'`, `'cred_...'`); `oc_usage_db.py:112` hardcodes `WHERE provider IN ('zai-coding-plan','kimi-code-plan-global')`; `usage_db_report.ACCOUNT_PROVIDERS` covers only 6 meters |
| `quota_readings`, `quota_samples` | `usage_db_quota.sample` (5-min timer + inside `build`), `import_history`, `import_reading`; folded at 45d by `usage_db_horizon.fold` | `usage_db_quota.pace_report`/`attach_pace`, `usage_db_report.quota_fits`, `oc_posture.read_logins`, `pane_tokens._burn` | `oc.sh usage_db sample` uses `connect()` (60 s, no `build_lock`); direct `usage_db_quota._connect(Path)` uses `busy_timeout=10000` (10 s) | `window` parsed by string slicing (`startswith("balance:")`, `":" in window`, `split(":", 1)`, `"month" in window.lower()`) across `usage_db_quota`, `usage_db_report`, `oc_posture`, `pane_tokens` |
| `tap_observations`, `state` (`tap:*`) | `usage_db_sources.ingest_tap`, `retire_tap_files`, `retire_legacy_tap` | `ingest_tap`, `unmatched_tap_count`, `usage_db_horizon.fold` | `build_lock` + `connect` (60 s) | `usage_db_sources.py:706` queries `matched_call IS NULL OR matched_call LIKE 'tap:%'`; per-file byte/inode cursors live in generic `state` KV under `tap:<path>` |
| `turns`, `tool_calls`, `turns_ingest_state` | `usage_db_turns.ingest_turns`, `write_rows`, `reclass`, `backfill_turns` | `oc_view_usage.forklift_programs`, `oc_relay.retained_ledger_rows` | `build_lock` + `connect` (60 s); reads `host.sqlite3` `?mode=ro` (30 s) | `host_receipts` uses `json_extract(body,'$.stamp')` and `json_extract(body,'$.recovery_id')`; `wording_kind()` prose regexes run on all unstamped turns with no cutover gate; `ToolClasses` loads `usage_db_tooltime_tt04/05.yaml` via PyYAML |
| `refusals`, `session_lines`, `prices` | `usage_db_refusals.ingest_refusals`, `usage_db_lines.label_lines`, `usage_db_prices.seed_prices` | `refusal_details`, `usage_db_report.refusals_cut`, `usage_db_lines.coverage`, `allocator_telemetry` | `build_lock` + `connect` (60 s) | `usage_db_refusals.SINGLE_ACCOUNT` covers only 3 providers; `oc_telemetry.py` hardcodes `TEST_PATH_RX`, `SCRATCH_PATH_RX`, `PRODUCT_EXT_RX`, `SHELL_PATH_TOKEN_RX` |
| Read-only CLI & App entry points | *(none — read only)* | `oc_usage_db` CLI, `oc_posture`, `allocator_status`, `oc_view_usage`, `pane_tokens.PaneTokens` | `oc_posture` `?mode=ro` 60 s; `pane_tokens` `?mode=ro` 20 s; **`oc_usage_db.main` currently opens `report`/`rates`/`speed`/`pace`/`query` via write-capable `usage_db_store.connect()`** (runs `CREATE TABLE`/`DROP VIEW`) | CLI read commands execute view/table DDL on every invocation |
