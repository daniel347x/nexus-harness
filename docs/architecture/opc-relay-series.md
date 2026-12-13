# The Series Relay — SQLite Authority (`engine.sqlite3`), Landing Checks, Piece Checks & C2 Guard

**Beacon tag:** `opc-relay-series` (Slice Catalog `[ap:C11LLO]`).
Related tags: `opc-engine`, `opc-room-api`, `opc-program-core`, `opc-basic`.
Not covered here: the proxy's `oc_relay_marker` module (outside this slice).
Neighbouring diagrams keep their own depth: [Program Core](opc-program-core.md),
[seat lifecycle](opc-seat-lifecycle.md), [data map](opc-data-map.md), and [stores](opc-stores.md).

**Scope:** Post-cutover Series Relay authority inside `engine.sqlite3` (12th module `"relay"` in
`Store.MODULES`, `OWNERS["relay"] = "relay"`, 16 physical `relay_*` tables + `relay_meta`),
full typed `RelayStore` owner/plan/evaluation/piece-check/audit-slot/recovery CAS API,
structured CLI verbs retiring live YAML/prose scrapers, `proc_witness` (`owner_boot_id`) liveness,
retargeted fail-closed `plugins/relay-leg-guard.ts` reading `Room.relay_roots` via `oc.sh room relay roots`,
one-way Workflowy relay projections, and immutable format-3 evidence on disk by SHA-256 via unchanged
`scripts/relay_file_records.py`.

---

## 1. Series Relay components, `engine.sqlite3` (`relay`) authority, and external boundaries

`scripts/engine/store.py:MODULES` includes `"relay"` (sole writer package `scripts/engine/relay/`).
All live series, standing-line, piece, leg, attempt, unstarted-leg, hand-up, evaluation,
delegated piece-check phase/record, audit, work-order, test-run, acceptance-recording, and
series-order state lives in `engine.sqlite3` gated on `relay_meta.migrated_at` (`exit 75` pre-cutover;
`~/.local/state/opencode-companion/relay/<CORE>.json` + `.lock` retired to one-time
`oc.sh relay migrate` input only, handling real production `relay-series/1` snapshots fail-closed).
`relay_series` stores non-empty unit labels (`unit_ap`), canonical Workflowy handles (`[ap:...]` or 36-char lowercase UUID) on ALL socket/evidence-home/prescreen/report capture-adoption slots (`prescreen_ap`, `prescreen_open_handle`, `report_ap`, `report_detail_ap`, `interim_report_ap`, `audit_{deferred_report,superseded_by,covered_by_report}_ap`, `audit_*_socket_ap`, `evidence_home_ap`), `worktree_path` (`NOT NULL`), `scratch_path` (`NULL` only when a series genuinely has no scratch root), nullable `branch`/`base_sha`/`head_sha` + distinct `credited_head_sha`, typed `cancel_requested`, `ruling_ap`, `plan_*` policy, typed runtime options (incl. `round_mode` for `--round`) & cast, and closing/prescreen/audit (`audit_{finder,adjudicator}_slot_{after,done}`)/report-recovery state (zero opaque `state_json` blob; `lump_with_ap` FK replaces copied `lumped_records`); `relay_pieces` preserves exact live semantics (`route IS NULL` on `risk = 'low'`; zero invented `'cheap'` route) alongside typed `done_when` item dicts, `touches`, `tests`, `size`, `_handle_check` `reopened_check_ap`, and `'retired'` exit state (refreshed strictly via UPSERT-only `apply_resume` retiring omitted open pieces to `state='retired'` and re-activating if re-added, paired with `ON DELETE RESTRICT` on `relay_piece_checks → relay_pieces`); `relay_legs` stores both current `session_id` and `own_sessions_json` (for `Room.relay_roots`), paired `destructive_ruling_ap` + `destructive_ruling_findings_json` (so `row_c2` exempts ONLY ruled findings), and typed `git_*` (incl. `git_acceptance_json`)/`facts_*` summaries; `relay_leg_attempts` enforces paired `'imported'`/`AT-T3-12` CHECK (live attempts require non-empty `agent` & `started_at`); `relay_evaluations` persists typed `git_integrity_json`/`receipts_*`/`facts_*` summaries; `relay_piece_checks` stores `_handle_check` `socket_ap`/`application_ap` and singular staged `observation_{value_json,published,error}` retry state (dropping write-only `observations`); `relay_acceptance_recordings` enforces `kind IN ('arming','P0','rerecorded')`; and `relay_series_orders` stores `_handle_check` `check_ap`, `flag_id`, `landing_stop`, `data_json`, and `step_up_json`.

```mermaid
flowchart TB
    subgraph CLI["CLI Entry Points (scripts/oc_relay.py &amp; scripts/relay_piece_checks.py · Zero Live Scrapers)"]
        CMD["oc.sh relay<br/>start · wait · status · seats · resume · cancel · prescreen · migrate<br/>Structured verbs: land · piece-check submit · audit finder-complete|verdict<br/>(Pre-migration writes exit 75; SeriesStore JSON+lock &amp; live scrapers DELETED)"]
        PID["scripts/proc_witness.py (W6-Ops-IPC)<br/>owner_pid + owner_start + owner_boot_id (replaces /proc/&lt;pid&gt;/stat process_start)"]
    end

    subgraph STORE["engine.sqlite3 · module 'relay' (Store.MODULES 12th · OWNERS['relay']='relay' · 16 tables + relay_meta)"]
        RS["relay_series (unit label · worktree/scratch · nullable branch/base/head + credited_head · cancel/ruling/round_mode/plan_*/cast_* · _handle_check prescreen/report/audit recovery · outcome/interim · owner_boot_id) + relay_meta"]
        RP["relay_standing_lines (S1..Sn) · relay_pieces (risk='low' -&gt; route IS NULL | risk='high' -&gt; decide|tests-first|frontier; state incl. 'retired'; _handle_check reopened_check_ap; UPSERT-only refresh)"]
        RL["relay_legs (canonical handle · role · status · session_id · own_sessions_json · destructive_ruling_findings · git_*/git_acceptance/facts_* · BACK/first_input/stall) · relay_leg_attempts (paired 'imported' CHECK) · relay_unstarted_legs<br/>relay_leg_handups (nullable SHAs · authored step_up / doubts / flag_detail) · relay_leg_refs · relay_evaluations (pending/history + git_integrity/receipts_*/facts_* + format-3 locators)"]
        RC["relay_piece_check_phases · relay_piece_checks (phase superset · _handle_check socket/application · action: release|reopen|escalate|not_applied · staged observation_{value,published,error} · ON DELETE RESTRICT)"]
        RA["relay_audits (canonical handle · slot_phase/first_input · verdict: GO|AMEND|NO-GO; conf: high|medium|low) · relay_work_order_items"]
        RT["relay_test_runs · relay_acceptance_recordings (arming|P0|rerecorded) · relay_series_orders (reopen|hand_up|stop|flag + _handle_check check_ap + flag_id/landing_stop/data_json/step_up_json)"]
        ROOM["Room.relay_{series,status,legs,audit,roots,pieces,standing_lines,handups,evaluations,piece_checks,test_runs,snapshot} (O(1) SQL)<br/>oc.sh room relay status|legs|audit|roots|pieces|standing-lines|handups|evaluations|piece-checks|test-runs"]
        RS --> RP & RL & RC & RA & RT
        RL --> RC
        RS & RP & RL & RC & RA & RT --> ROOM
    end

    subgraph EVIDENCE["Runtime Adapters, Migrated Relay Callers, Retargeted C2 Guard &amp; Format-3 Evidence"]
        RTAD["Runtime: Room.socket · first_input_witness() · git · oc_usage_db"]
        SBCB["Migrated Live Relay Readers (Zero SeriesStore / oc_relay.owner_alive)<br/>engine/switchboard/return_lanes.py (_series_state, _series_owner_alive -&gt; Room.relay_status)<br/>conductor_bookkeeping.py (relay_return_evidence, reconcile_start -&gt; Room.relay_status)"]
        GUARD["plugins/relay-leg-guard.ts (retargeted in T3-P7 after PB-P5)<br/>relayRoots -&gt; bash oc.sh room relay roots --session &lt;legID&gt; --json (5 s bound)<br/>Enforces [worktree, scratch] (or [worktree] if scratch NULL); FAILS CLOSED if roots unreadable"]
        FILES["SCRATCH/relay/&lt;CORE&gt;/* (immutable format-3 JSON artifacts on disk via unchanged relay_file_records.write_artifact)<br/>Referenced by evidence_file/evidence_sha256 / artifact_path/artifact_sha256"]
        WF["Workflowy Series Root · Leg Sockets · Pre-screen · Series Report<br/>(STRICTLY ONE-WAY rendered mirrors)"]
    end

    CMD -->|"Store.write('relay')"| RS
    CMD --> PID & RTAD
    ROOM -->|"Room.relay_status (self.store / Store.reader)"| SBCB
    ROOM -->|"oc.sh room relay roots --json"| GUARD
    RS -.->|"one-way render"| WF
    RL & RT -.->|"path + sha256"| FILES
```

---

## 2. Owner loop, C1–C17 landing gate, delegated piece checks & series close

```mermaid
flowchart TD
    ST["start() · validate_start()<br/>commits relay_series (incl. scratch_path, plan_*, cast_*, options), relay_standing_lines, relay_pieces, initial leg &amp; acceptance<br/>spawns detached owner with proc_witness (owner_boot_id)"] --> OWN["owner(): one leg at a time via RelayStore CAS &amp; Room.relay_snapshot"]
    OWN --> NEXT["prepare_next() · next_seat()<br/>reads relay_pieces (P0 or route=='frontier' -&gt; implementer; low/route NULL -&gt; step-down)"]
    NEXT -->|"all done or cap"| CLOSE["close_series() · build_prescreen()<br/>reads relay_test_runs &amp; relay_evaluations · stages format-3 blind+open JSON (SHA-256)"]
    NEXT -->|"next leg prepared"| RUN["start_with_fallback() / defer_step_up()<br/>records relay_leg_attempts + session_id/own_sessions_json (or archives to relay_unstarted_legs); adopts via first_input_witness"]
    RUN --> LAND["Leg calls oc.sh relay land -&gt; commits relay_leg_handups + relay_leg_refs<br/>--step-up · --doubts / --doubts-file · --flag-detail / --flag-detail-file<br/>Authored columns, never an evaluation or note fallback"] --> GATE["landing_check(): fixed table C1..C17<br/>(C2 destructive_scan · C10 test_integrity_delta · C14a row_c14a)<br/>commits relay_evaluations, relay_test_runs &amp; credit_landing (advancing credited_head_sha); renders facts one-way"]
    GATE -->|"BACK (1 retry)"| BACK["send_back() / observe_back()"] --> GATE
    GATE -->|"credited"| OWN
    GATE -->|"C14a held + delegation armed"| PC["relay_piece_checks.advance_piece_checks()<br/>updates relay_piece_check_phases + relay_piece_checks; checker calls oc.sh relay piece-check submit<br/>_finish_phase() applies cheap reopens via RelayStore.apply_resume CAS"]
    PC -->|"continued"| OWN
    PC -->|"escalated / stop"| STOP["Journaled stop in relay_series (Conductor woken)<br/>Working resume via RelayStore.apply_resume CAS<br/>Plan + leg re-entry + explicit reopen clearing commit atomically"]
    CLOSE --> AUDIT["run_audit_pair()<br/>updates relay_audits slots; finder calls oc.sh relay audit finder-complete -&gt;<br/>adjudicator calls oc.sh relay audit verdict (GO|AMEND|NO-GO + relay_work_order_items)"]
    AUDIT --> REP["write_report() · complete_report_links() (STRICTLY ONE-WAY render from SQLite; report_key/artifact recovery)"]
```

---

## 3. Authoritative inventory of SQLite tables, CLI verbs, guard & evidence

| File | Symbol / surface | Authoritative post-cutover behavior |
|---|---|---|
| `scripts/engine/relay/schema.py` | `SCHEMA_NAME = "relay"`, 16 physical `relay_*` tables + `relay_meta` | Owns `relay_series` (trimmed label `unit_ap`, canonical Workflowy `_handle_check` on ALL socket/evidence-home/prescreen/report capture-adoption columns, `worktree_path`, nullable `scratch_path`, nullable `branch`/`base_sha`/`head_sha` + distinct `credited_head_sha`, `cancel_requested`, `ruling_ap`, `round_mode`, `plan_*`, typed options/cast, closing/prescreen (`prescreen_ap`, `prescreen_open_handle`)/audit (`audit_{finder,adjudicator}_slot_{after,done}`)/report recovery, typed `outcome_*`/`interim_*`/`report_error`, `owner_boot_id`), `relay_standing_lines`, `relay_pieces` (`(risk='low' AND route IS NULL) OR (risk='high' AND route IN ('decide','tests-first','frontier'))`, `state` incl. `'retired'`, `_handle_check` `reopened_check_ap`, `touches`/`tests`/`size`, typed `done_when` item dicts), `relay_legs` (canonical handle `socket_ap`, expanded runtime `status`, paired `destructive_ruling_ap`+`destructive_ruling_findings_json`, typed `git_*` incl. `git_acceptance_json`/`facts_*`, BACK/first_input/stall/own_sessions), `relay_leg_attempts` (nullable `agent`/`started_at` + `'imported'` paired CHECK for `AT-T3-12`, live statuses enforce non-empty `agent` & `started_at`), `relay_unstarted_legs` (canonical handle `socket_ap`), `relay_leg_handups` (nullable `head_sha`/`base_sha`), `relay_leg_refs`, `relay_evaluations` (typed `git_integrity_json`/`receipts_*`/`facts_*` + format-3 locators), `relay_piece_check_phases`, `relay_piece_checks` (`prepared|followup|resolved`, `_handle_check` `socket_ap`/`application_ap`, `action: release|reopen|escalate|not_applied`, singular staged `observation_{value_json,published,error}`, `ON DELETE RESTRICT` on `relay_pieces`), `relay_audits` (canonical handle `socket_ap`, `slot_phase`, `GO|AMEND|NO-GO`, `high|medium|low`), `relay_work_order_items`, `relay_test_runs`, `relay_acceptance_recordings` (`kind IN ('arming','P0','rerecorded')`), and `relay_series_orders` (`_handle_check` `check_ap`, `flag_id`, `landing_stop`, `data_json`, `step_up_json`) (zero opaque state blobs, zero SQL `json_extract`). |
| `scripts/engine/relay/store.py` | `RelayStore` | Sole CAS writer inside `Store.write("relay")` (full owner/cancel/cast/plan/`credit_landing`/UPSERT-only `apply_resume` retiring omitted open pieces to `state='retired'` & re-activating if re-added/`defer_or_archive_leg`/attempt [live statuses only]/evaluation [`git_integrity`]/piece-check/audit-slot APIs, `create_series` preserving `lump_with_ap`/`round_mode` & defaulting `record_format=3`, grouped `destructive_ruling`, `git_acceptance`, `data`/`step_up` orders, pre-`wait_auditor` `slot_after`, + O(1) static readers incl. 1-CTE batched `load_series_snapshot`; zero generic transaction escape hatch); emits `RELAY_KINDS` (`RECORD_ONLY`); enforces `relay_meta.migrated_at` (`exit 75` pre-cutover) and `proc_witness` owner liveness. |
| `scripts/engine/relay/migrate.py` | `oc.sh relay migrate` | Quarantined one-time offline fail-closed importer from legacy `~/.local/state/opencode-companion/relay/*.json` + `.lock` (refusing `relay_owner_alive`, accepting omitted `"schema"` and session-only `attempts[]` as `status='imported'` for `AT-T3-12` while failing closed on any present `"schema"` != `"relay-series/1"` or missing/blank `session`/corrupt `attempts[]`, importing omitted `record_format` as `1`, importing all 14 live production `relay-series/1` snapshots — unit labels, canonical Workflowy handles across all 10 `R7-2` recovery columns, `options.round` → `round_mode`, nullable `branch`/`base_sha`/`head_sha` & handup SHAs, `'rerecorded'` acceptance recordings with `paths` unpacking, dict-shaped `destructive_ruling`, `audit_progress.slots.{finder,adjudicator}.{after,done}`, `stops[].landing_stop`/`flags[].{id,data,step_up}`, `leg.git.acceptance` → `git_acceptance_json`, `evaluation.git.value.integrity` → `git_integrity_json`, leg/eval `facts_*`/`leg.git` summaries, `prescreen_run.open_handle`, singular `piece_checks[].observation`, topological parent-before-child `lump_with_ap` ordering where standalone `.json` wins over stale `lumped_records[]` — plus `AT-T3-12` canonical fixtures, preserving `(risk='low', route IS NULL)`, normalizing `ROLES` & `'med' → 'medium'`, setting `owner_boot_id = NULL` on stopped legacy rows, stamping `relay_meta.migrated_at` in one transaction). |
| `scripts/oc_relay.py` · `scripts/relay_piece_checks.py` | `start`, `owner`, `seats`, `cancel`, `resume`, `landing_check`, `oc.sh relay land`, `piece-check submit`, `audit finder-complete|verdict`, `advance_piece_checks`, `write_report`, `build_prescreen` | All live operational reads/writes go through `Room.relay_*` / `RelayStore` and `proc_witness` (ignoring `state='retired'` pieces in scheduling/close, reading `git_acceptance_json`/`git_integrity_json`/`data_json`/`round_mode`, dropping write-only `record["observations"]`); `SeriesStore` JSON+lock, raw `/proc/<pid>/stat` `process_start`, live YAML/prose scrapers (`verdict_title`, `work_order_count`, `RUNNER_*`, `parse_piece_check`) deleted; Workflowy pages render strictly one-way. |
| `scripts/engine/room.py` · `scripts/oc_room.py` | `Room.relay_{series,status,legs,audit,roots,pieces,standing_lines,handups,evaluations,piece_checks,test_runs,snapshot}`, `oc.sh room relay ...` | Read-only O(1)-query batched SQL views over `Store.reader()` enforcing `RelayStore.require_migrated` upfront on EVERY method including `Room.relay_roots`; `Room.relay_status` projects `outcome`, `ended`, `stop_generation`, `interim_return`, `report_error`, `cancel_requested`, `credited_head_sha`, `audit_status`, and live `owner_alive` via `proc_witness.witness_matches`; `Room.relay_roots(session_id)` resolves `worktree` & nullable `scratch` via `relay_legs.session_id` (and whole-column `own_sessions_json` fallback without `json_extract`); `Room.relay_snapshot(include_lumped=True)` runs 1 recursive CTE + fixed batched table queries. |
| `scripts/engine/switchboard/return_lanes.py` · `scripts/conductor_bookkeeping.py` | `_series_state`, `_series_owner_alive`, `relay_return_evidence`, `BookkeepingRuntime.reconcile_start` | Migrated off `oc_relay.SeriesStore` / `owner_alive` onto `Room.relay_status` (`return_lanes._relay` reuses Switchboard's open `self.store`, zero extra FDs; `conductor_bookkeeping` reads via `Store.reader()`, zero JSON fallback). |
| `scripts/relay_file_records.py` | `write_artifact(path, payload) -> {"file","bytes","sha256"}`, `file_locator`, `read_locator` | Unchanged canonical immutable format-3 JSON artifact staging under `SCRATCH/relay/<CORE>/` verified by SHA-256 (referenced from `relay_evaluations`, `relay_leg_handups`, `relay_series.{report,prescreen}_artifact_*`, and `relay_test_runs`). |
| `plugins/relay-leg-guard.ts` | `relayRoots`, `commandRefusal`, `relayScope`, `setupRelayLegGuard` | Uses `PB-P5`'s `loadStampRows()`/`loadLifecycleCommands()` for scope/service rules and retargets `relayRoots` onto `bash <stableEntry("scripts/oc.sh")> room relay roots --session <legID> --json` (5 s bound; zero JSON directory reads, zero `bun:sqlite`). Enforces `[worktree, scratch]` (or `[worktree]` when `scratch` is null) and **fails closed** on scoped `rm -r` / `git branch|push --delete` if roots cannot be verified; non-relay/auditor sessions and non-root commands stay untouched. |

---

## 4. Retired drift seams and preserved deliberate policies

### Retired drift seams (enforced by `scripts/test_t3_guards.py` `N6`, `N11–N13`)
1. **State outside `engine.sqlite3`:** `SeriesStore` JSON+lock files retired (`oc.sh relay migrate` one-time input only); `return_lanes.py` and `conductor_bookkeeping.py` migrated onto `Room.relay_status`; `plugins/relay-leg-guard.ts` retargeted onto `Room.relay_roots` fail-closed.
2. **Prose/YAML parsing as operational authority:** Structured CLI verbs (`land`, `piece-check submit`, `audit finder-complete|verdict`) and `relay_test_runs` replace live YAML/prose/title/runner scrapers.
3. **Internal enum drift (without invented values):** `relay_audits` adds `NO-GO` and aligns `confidence` to `high|medium|low` while `relay_pieces.route` preserves live `NULL` on `risk = 'low'` (no invented `'cheap'` value).
4. **Raw `/proc/<pid>/stat` witness:** `process_start` replaced by shared `proc_witness` (`owner_boot_id`).

`relay_leg_handups` owns the three authored columns: `step_up TEXT NULL`,
`doubts TEXT NOT NULL DEFAULT ''` and `flag_detail TEXT NOT NULL DEFAULT ''`.
`RelayStore.record_handup` commits them with the submission and refs; the importer
preserves them, and Room projects them unchanged. `none` becomes SQL NULL for
`step_up`. Addendum and stronger-seat consumers use these columns directly, with
no evaluation overlay or note fallback. Working `RelayStore.apply_resume` also
commits leg re-entry metadata and explicit reopen clearing in its one series CAS;
clearing markers preserves historical orders, flags, piece state and both heads.

### Preserved deliberate policies
1. **Immutable format-3 disk evidence by SHA-256:** Large leg evaluations, pre-screen bundles, and test artifacts stay as immutable canonical JSON files under `SCRATCH/relay/<CORE>/` referenced by path + SHA-256.
2. **Positive first-input adoption witness (`classify_found_start`):** Leg session adoption still requires an exact accepted-input receipt (`Room.socket` + `first_input_witness`).
3. **C2 destructive-command guard (`relay-leg-guard.ts`):** Refuses named destructive commands only in metadata-identified relay legs and their helpers, leaving auditors and read-only commands untouched.
4. **Format 1 / 2 historical read compatibility:** New series default to `record_format = 3`; historical format-1/2 notes remain readable as history.
