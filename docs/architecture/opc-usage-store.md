# Usage ledger (`usage.sqlite`): schema, ingest, turns, fold, and readers

**Beacon tag:** `opc-usage-store`. Related tags: `opc-stores` ([diagram](opc-stores.md)),
`opc-provider-billing` ([diagram](opc-provider-billing.md)),
`opc-proxy-plugins` ([diagram](opc-proxy-plugins.md)),
`opc-allocator` ([diagram](opc-allocator.md)), `opc-data-map` ([diagram](opc-data-map.md)),
`opc-neon-usage` ([diagram](opc-neon-usage.md)).

**Scope:** `~/.local/state/opencode-companion/usage.sqlite` at schema v6: the read-only
`usage_db_store.connect(..., readonly=True)` path (`?mode=ro`, `PRAGMA query_only=ON`, 60 s) for every CLI
and App reader, the atomic `BEGIN IMMEDIATE` `migrate_v6` that runs only on explicit write opens under
`usage_db_horizon.build_lock`, the additive v6 typed columns, the promoted `W6-Host-Store`
`host.sqlite3:receipts` columns read directly, the `cutover_flipped_at`-gated `wording_kind` prose path, and
the stdlib `tomllib` taxonomies `config/{tool_taxonomy,repo_path_kinds}.toml` (the PyYAML
`usage_db_tooltime_tt04/05.yaml` files are deleted). Also every ingest pass (`oc_usage_db.build` and
`usage_db_quota.sample`), the 30-day detail / 45-day quota horizon fold, turn and tool-call classification,
and all report and Manager App readers. `usage.sqlite` is a companion store outside `engine.sqlite3`.

## 1. Ingest pipeline, schema v6, locking, and read-only readers

```mermaid
flowchart LR
    subgraph Sources["Read-Only Upstream Sources & TOML Taxonomies"]
        OCDB[("opencode.db<br/>(?mode=ro · 30 s)")]
        HDB[("claude-headless/host.sqlite3<br/>(?mode=ro · 30 s · promoted receipts columns:<br/>mail_id, mail_kind, mail_origin, author_kind, stamp_row, recovery_id)<br/>+ ~/.claude/projects/*.jsonl + call-timing/")]
        ENGRO[("engine.sqlite3 (?mode=ro)<br/>msg_counters.cutover_flipped_at (value epoch)<br/>+ msg_messages when cutover_state='live'")]
        TAPF[("openai-usage-YYYY-MM-DD.jsonl<br/>(proxy stream_observation tap)")]
        BILLF[("billing-identity/YYYY-MM-DD.jsonl<br/>(billing-identity.ts plugin)")]
        REFF[("requests.jsonl + seat-refusals.jsonl<br/>(proxy log + Claude guard journal)")]
        METERS["oc.sh usage --json<br/>(5-min usage-db-sample.timer)"]
        TOML["config/tool_taxonomy.toml (tt0.6, stdlib tomllib;<br/>tt04/05.yaml & PyYAML deleted)<br/>config/repo_path_kinds.toml (stdlib tomllib)"]
    end

    subgraph Writers["Ledger Build & Quota Writers"]
        BLD["oc_usage_db.build (15-min timer)<br/>acquires usage_db_horizon.build_lock flock<br/>usage_db_store.connect (readonly=False · timeout=60 · busy_timeout=60000)<br/>runs atomic BEGIN IMMEDIATE migrate_v6 once (schema_version=6)"]
        SRC["usage_db_sources.py<br/>ingest_opencode · classify_sessions (typed is_subagent,<br/>seat_role_id, work_kind, attribution_kind, launched_by)<br/>ingest_tap (tap_observations.match_kind + tap_state; zero LIKE 'tap:%')<br/>ingest_billing (allocator_providers.billed_providers)<br/>retire_tap_files (7d post-EOF)"]
        CLNEON["usage_db_claude.ingest_claude<br/>usage_db_neon.ingest_neon"]
        TRN["usage_db_turns.py<br/>ingest_turns · write_rows · reclass · backfill_turns<br/>host_receipts (direct promoted columns; zero json_extract)<br/>wording_kind gated off on live turns >= cutover_flipped_at<br/>ToolClasses (config/tool_taxonomy.toml tt0.6)"]
        REFP["usage_db_refusals.ingest_refusals (single_account_map)<br/>usage_db_phases.stamp_phases · usage_db_lines.label_lines (leg_number)<br/>usage_db_prices.seed_prices · price_calls"]
        QUOTA["usage_db_quota.py<br/>sample · import_history · import_reading<br/>_rows_from_reading (typed meter_kind, rollup_kind, budget_period_kind)<br/>_connect (busy_timeout=60000; never runs migrate_v6)"]
        HOR["usage_db_horizon.fold (daily in build)<br/>30d detail -> daily (DAILY_KEYS preserved verbatim)<br/>45d quota_readings edges -> incremental_vacuum"]
    end

    subgraph DB["usage.sqlite v6 (WAL · synchronous=NORMAL · Pre-Cutover Rows Immutable)"]
        T1[("sessions (+native_id, is_subagent, agent_id, seat_role_id, work_kind,<br/>attribution_kind/source, launched_by)<br/>programs (+unit_kind, owner_ref)<br/>calls (+billing_provider, billing_account_label/kind; billing_account untouched)")]
        T2[("quota_readings (+meter_kind, window_kind, parent_window,<br/>rollup_kind, window_scope_model, budget_period_kind)<br/>quota_samples · refusals · prices · session_lines (+leg_number) · daily")]
        T3[("tap_observations (+match_kind) · tap_state<br/>turns · tool_calls · turns_ingest_state · state · builds")]
        VIEWS["Views: usage_totals · usage_ledger_calls<br/>call_details (+billing cols) · session_rows · refusal_details"]
    end

    subgraph Readers["Read-Only CLI, Allocator, and App Readers (Zero Migration Writes)"]
        CLI["oc_usage_db.main (report/rates/speed/pace/horizon dry-run)<br/>connect(..., readonly=True · ?mode=ro · query_only=ON · 60 s)"]
        REP["usage_db_report.py<br/>parse_account_filter (11 plans) · typed billing & quota cols<br/>make_report · make_rates · refusals_cut · make_speed_report"]
        POSR["oc_posture (?mode=ro 60 s) · allocator_status (?mode=ro)<br/>oc_view_usage (?mode=ro · sessions.launched_by)<br/>usage_db_quota.pace_report (typed meter_kind)"]
        PT["transcription-pane/pane_tokens.py<br/>PaneTokens (?mode=ro 20 s · PRAGMA data_version)<br/>typed meter_kind/rollup_kind + allocator_providers order"]
        TEL["scripts/oc_telemetry.py<br/>path_kind · classify · test_side_of<br/>(config/repo_path_kinds.toml; path regexes deleted)"]
    end

    OCDB --> SRC & TRN & REFP
    HDB --> CLNEON & SRC & TRN
    ENGRO --> TRN
    TAPF --> SRC
    BILLF --> SRC
    REFF --> REFP
    TOML --> TRN & TEL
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

## 2. Schema v6, locking, and typed columns

| Surface | Writer(s) | Reader(s) | Lock / busy timeout | Typed columns and invariants |
|---|---|---|---|---|
| `sessions`, `programs` | `usage_db_sources.classify_sessions`, `upsert_session` | `usage_totals`, `call_details`, `usage_db_report`, `oc_view_usage`, `oc_posture`, `pane_tokens` | `build_lock` + `connect` (`timeout=60`, `busy_timeout=60000`) | Additive `sessions.(native_id, is_subagent, agent_id, seat_role_id, seat_role_source, work_kind, attribution_kind, attribution_source, launched_by)` with `CHECK` enums and `idx_sessions_native`/`idx_sessions_seat_role_id`/`idx_sessions_attribution`: zero `LIKE '%/agent-%'`, zero `;`-packed `attribution` parsing, zero `json_extract(s.metadata,'$.launched_by')`; `programs.(unit_kind, owner_ref)` with `idx_programs_unit_kind` retires colon-splitting `programs.id` while the PK stays; `migrate_v6` backfills once from `oc_stamp` and the legacy metadata |
| `calls`, `daily` | `ingest_opencode`, `ingest_claude`, `ingest_neon`, `ingest_tap`, `ingest_billing`, `price_calls`, `stamp_phases`, `usage_db_horizon.fold` | `usage_totals`, `usage_ledger_calls`, `call_details`, `usage_db_report`, `oc_posture`, `pane_tokens`, `allocator_status` | `build_lock` + `connect` (60 s); `horizon` dry-run `?mode=ro` (60 s) | Additive `calls.(billing_provider, billing_account_label, billing_account_kind)` + `idx_calls_billing`; `migrate_v6` populates them only where `billing_provider IS NULL` via `allocator_providers.normalize_billing_account` and **never rewrites** pre-cutover `calls.billing_account` (`'go'`, `'main'`, `'personal'`, `'cred_...'` stay byte-identical); post-cutover writes set both, and `call_details` projects the new columns; `DAILY_KEYS = ("day","provider","model","program_root","seat_role","billing_account")` stays verbatim so the 30-day fold splits no account; `usage_db_report` deletes `ACCOUNT_PROVIDERS`/`RATE_METERS` for `parse_account_filter`/`rate_meters`/`subscription_family_display` |
| `quota_readings`, `quota_samples` | `usage_db_quota.sample` (5-min timer + inside `build`), `import_history`, `import_reading`; folded at 45d by `usage_db_horizon.fold` | `usage_db_quota.pace_report`/`attach_pace`, `usage_db_report.quota_fits`, `oc_posture.read_logins`, `pane_tokens._burn` | `oc.sh usage_db sample` uses `connect()` (60 s, no `build_lock`); direct `usage_db_quota._connect(Path)` raises `PRAGMA busy_timeout=60000`; `sample` never runs `migrate_v6` | Additive `quota_readings.(meter_kind, window_kind, parent_window, rollup_kind, window_scope_model, budget_period_kind)` populated by `rows_from_reading` and backfilled once; every `window` string slice (`startswith("balance:")`, `":" in window`, `split(":", 1)`, `"month" in window.lower()`) is retired in `usage_db_quota`, `usage_db_report`, `oc_posture` and `pane_tokens` |
| `tap_observations`, `state` (`tap:*`) | `usage_db_sources.ingest_tap`, `retire_tap_files`, `retire_legacy_tap` | `ingest_tap`, `unmatched_tap_count`, `usage_db_horizon.fold` | `build_lock` + `connect` (60 s) | Additive `tap_observations.match_kind` (`unmatched`/`native`/`supplemental`, indexed) retires `matched_call LIKE 'tap:%'` while the synthesized `calls.id = 'tap:' + response_id` stays untouched; new `tap_state(path, offset, inode, since, schema_v, updated_at)` retires the generic `state` `tap:*` keys (live code reads/writes `tap_state` only); `migrate_v6` copies the legacy rows into it inside its atomic transaction and the legacy rows retire with their expired files |
| `turns`, `tool_calls`, `turns_ingest_state` | `usage_db_turns.ingest_turns`, `write_rows`, `reclass`, `backfill_turns` | `oc_view_usage.forklift_programs`, `oc_relay.retained_ledger_rows` | `build_lock` + `connect` (60 s); reads `host.sqlite3` `?mode=ro` (30 s) | `host_receipts` selects the promoted `receipts` columns (`sid, mid, mail_id, mail_kind, mail_origin, author_kind, stamp_row, recovery_id, body`) directly, zero `json_extract(body, ...)`; `kind_source` is closed (`mail`, `host_receipt`, `stamp`, `receipt`, `runtime`, `structural`, `wording`) with the typed/structural rules always active (mail, stamp, recovery, runtime, `ordinal == 0` → `launch`, `manager == True` → `human`); `wording_kind` prose regexes run only while `not post_cutover` (`source == "live"` and `t["at"] >= int(cutover_flipped_at) * 1000`, the counter read once per pass from `engine.sqlite3:msg_counters` in epoch seconds when `cutover_state='live'`), otherwise an unmatched live turn is `unknown`/`runtime`; `original`/`history` and `cutover_flipped_at=None` keep legacy wording; `ToolClasses` loads `config/tool_taxonomy.toml` (tt0.6, stdlib `tomllib`, zero PyYAML) |
| `refusals`, `session_lines`, `prices` | `usage_db_refusals.ingest_refusals`, `usage_db_lines.label_lines`, `usage_db_prices.seed_prices` | `refusal_details`, `usage_db_report.refusals_cut`, `usage_db_lines.coverage`, `allocator_telemetry` | `build_lock` + `connect` (60 s) | `usage_db_refusals` deletes `SINGLE_ACCOUNT` for `allocator_providers.single_account_map(include_refusal_defaults=True)` and reads routes through `transport_routes.route_providers()`; `session_lines.leg_number` is typed; `oc_telemetry.path_kind` reads `config/repo_path_kinds.toml` (stdlib `tomllib`), retiring `TEST_PATH_RX`, `SCRATCH_PATH_RX`, `PRODUCT_EXT_RX`, `SHELL_PATH_TOKEN_RX` |
| Read-only CLI & App entry points | *(none — read only)* | `oc_usage_db` CLI, `oc_posture`, `allocator_status`, `oc_view_usage`, `pane_tokens.PaneTokens` | `oc_usage_db.main` read commands (`report`, `rates`, `speed`, `pace`, `horizon` dry-run) open `usage_db_store.connect(..., readonly=True)` (`?mode=ro`, `PRAGMA query_only=ON`, `busy_timeout=60000`) and run zero DDL; `oc_posture.main` opens `?mode=ro` 60 s, but `build_posture` calls `read_logins(..., read_only=False)` which falls back to writable `pace_report(str(db_path))` on `sqlite3.OperationalError` (`oc_posture.py:352-357,983`); `allocator_status` `?mode=ro`; `oc_view_usage` `?mode=ro`; `pane_tokens` `?mode=ro` 20 s | `migrate_v6` runs only on explicit write-path opens, inside ONE atomic `BEGIN IMMEDIATE` transaction under `build_lock`; a crash rolls back with zero partial state; existing views (`usage_totals`, `usage_ledger_calls`, `call_details`, `session_rows`, `refusal_details`) stay backward-compatible for running `C0` readers until the App restart |
