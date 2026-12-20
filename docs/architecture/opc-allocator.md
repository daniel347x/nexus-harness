# Seat Allocator: `engine/alloc` v4, `A1` directives, `A2` telemetry, `A5` `X1`/`X7` fillers, and `choose_seat`

**Beacon tags:** `opc-allocator`, `opc-allocator-agent`.
**Related diagrams:** [DeepSeek pool choice](opc-pool-choice.md) (`opc-pool-choice`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [program cards and seal](opc-cards-reports.md) (`opc-cards-reports`).
**Status:** Authority edges (§1–§2) updated in place for Authority Track 2 (`[ap:5PS34L]` rev 6, Piece 6 / Option 5A) across `scripts/engine/alloc/store.py`: `Allocator.commit_directive_and_notify` admits attested open non-legacy `desk-run` via core `sessions.active_desk_run` with honest `actor_sid`, preserving `role:primary`-only R15(c) `lines_fixed`, refusing `desk-run` setting `lines_held_by_dan = 1`, excluding standing `role:desk` and `program:<P>`, and keeping `_authorize_alloc_act` (queue, holds with `owner_seat` CHECK, spikes, global/overlay/program ladders) strictly unchanged on existing owners. Updated in place for `[ap:KTMN9J]` rev 3 Stage 2 (`oc_optimizer.py --ladder` + `prefer_quick=True` client path and current OpenRouter-cash preflight prose).

The Seat Allocator owns 11 kept tables in `engine.sqlite3` (`alloc` schema v4, floors 4/4, zero DDL defaults), per-program queue/hold/policy/ladder/spike/directive records, the `F3` executable `X1`/`X7` fillers, the single start-side seat chooser (`choose_seat` with `K2 L1` `oc_seat.py` `pool_read` forwarding), read-only `usage.sqlite` telemetry (`A2` `allocator_telemetry.py`), and `Room`-only running-pool attribution (`A6` `oc_running_accounts.py`). Legacy look/price/artifact/report/actuation/notice/crunch tables, global-closure tables, dedicated background-session tables, directive-retry payload hashing, and recorded spike starts (`[ap:95BZJ7]`) are removed.

## 1. Allocator writers, `("alloc", "state")` compositions, `F3` `X1`/`X7` fillers, `A2`/`A6` readers, and `choose_seat`

```mermaid
flowchart LR
    AH["role:allocator holder (I-3)"] -->|"oc_allocator + allocator_actuation (A1) + oc_room<br/>commit_directive_and_notify ('alloc','state'; refused lines_fixed)<br/>queue · hold · lift · spike (NO ladder writes)"| AL[("engine/alloc (schema v4 · 11 tables)<br/>alloc_program_policy · alloc_queue (incl. lines_fixed)<br/>alloc_holds (owner_seat CHECK) · alloc_hold_blockers<br/>alloc_spikes (pending|late|expired)<br/>alloc_spike_programs · alloc_spike_families<br/>alloc_ladders · alloc_ladder_rungs<br/>alloc_directives · alloc_directive_seats")]
    PM["role:primary holder (I-3)"] -->|"global/overlay/program ladders · queue (incl. lines_fixed)<br/>hold · spike · directive (may override lines_fixed)"| AL
    PS["program:[ap:P] seat (I-3)"] -->|"own program's queue · hold · spike<br/>and program-scoped ladders (R14) only (NO directives)"| AL
    DR["active open non-legacy desk-run<br/>(core sessions.active_desk_run -> Room.desk_open_run_for_session)<br/>honest actor_sid · standing role:desk &amp; non-open runs refused"] -->|"commit_directive_and_notify ONLY (Option 5A)<br/>refused lines_fixed &amp; lines_held_by_dan=1;<br/>_authorize_alloc_act queue/holds/spikes/ladders REFUSED no_authority"| AL

    SL["oc.sh seal & quick-lead --done (Unit 5)<br/>in seal ('alloc','state',...) tx via F3 X7"] -->|"Allocator.on_program_sealed<br/>lifts holds & removes queue entries"| AL
    QA["launch · quick · steer · resume · card-done<br/>on ('alloc','state') composition"] -->|"create/set/remove queue · create_hold ·<br/>release_on_resume inside owning act tx"| AL

    KJ["oc-allocator-loop.{service,timer}<br/>job:oc-allocator-loop (pause-class, act 1; Dan [ap:ERSQ0A])"] -->|"reconcile_step · prune_step<br/>own alloc_* rows only (zero steers)"| AL

    AL -->|"allocator_actuation.send_steer -> Mail.send (I-5)"| MS[("state.messages")]
    AL -->|"Room.program(P, tx) inside alloc write"| RM["Room (I-4 · 135 methods)"]
    AL -. "one-way mirror after commit" .-> WF[("Workflowy mirror")]

    SA["Start · helper · fork · adopt · optimizer acts (oc_seat.py K2 L1 · oc_optimizer --ladder · oc_html)<br/>_walk_choose_seat_and_start + _merge_pool_read + prefer_quick=True + F3 X1"] -->|"choose_seat (b1) +<br/>background_seat_policy.check_launch"| CS["oc_seat_posture +<br/>background_seat_policy"]
    CS -->|"Room.program · Room.allocator(P) ·<br/>ladders · one-hop parent/source seat & row"| RM
    SA -->|"F3 X1 gate: Neon -> neon_gate.require_open;<br/>OpenCode -> Desk D-368 OpenRouter preflight +<br/>Kimi R17 pool_start_gate (pool_at_limit)"| F3["engine/alloc/fillers.py (A5)<br/>X1 record writes immutable<br/>sessions.{pool,pool_read} only"]
    CS -->|"A3/A4 stateless live provider reads for R5 pooled groups<br/>(oc_usage_api -> oc_usage_{go,ollama,cmdcode,opendesign});<br/>declared OpenRouter pool identity continues to F3 admission"| PV["Provider usage endpoints"]
    CS -->|"model_entry · call_families · background_work ·<br/>pool_start_gate"| CT["config/allocator-providers.json<br/>scripts/.oc_config.json"]

    RO["Read-only Displays & Telemetry (A2 · A6)<br/>oc_posture.py (Room + meters + 6h usage.sqlite)<br/>allocator_telemetry.py (v7 usage.sqlite rates/speed/costs)<br/>oc_running_accounts.py (Room.open_sessions -> pool_map)"] --> RM
    RO --> UDB[("usage.sqlite (read-only)")]
```

## 2. Schema v4 (11 kept tables), `A2`/`A6` consumers, and removed mechanisms

- **Exact 11 kept `alloc_*` tables (`SCHEMA_CODE_VERSIONS["alloc"] = (4, "kept")`, `scripts/engine/alloc/schema.py`):** `alloc_program_policy`, `alloc_queue` (`demand_lines`, `share`, `lines_fixed`), `alloc_holds` (`owner_seat` CHECK strictly `'role:primary' | 'role:allocator' | 'program:[ap:XXXXXX]'`, `created_by`), `alloc_hold_blockers`, `alloc_spikes` (`state IN ('pending', 'late', 'expired')`), `alloc_spike_programs`, `alloc_spike_families`, `alloc_ladders`, `alloc_ladder_rungs` (`tier IN ('preferred', 'acceptable', 'last_resort')`), `alloc_directives` (`directive_version`, `message_id`, `lines_held_by_dan`, `has_line_summary`/`line_summary`, `has_message_body`/`message_body`), `alloc_directive_seats`.
- **Write-authority matrix (`scripts/engine/alloc/store.py`, `[ap:5PS34L]` rev 6 Piece 6 / Option 5A):** `commit_directive_and_notify` inside `Store.write(("alloc", "state"))` admits `role:allocator`, `role:primary`, or an attested open non-legacy `desk-run` via core `sessions.active_desk_run` (refusing `not_holder` for standing `role:desk`, `program:<P>`, and non-open/legacy/unattested `desk-run`; failing closed `unknown_coverage` when `desk_runs` is absent; recording honest `actor_sid` with zero impersonation). R15(c) `alloc_queue.lines_fixed` still admits strictly `role:primary` alone (refusing `lines_fixed`), and `lines_held_by_dan = 1` refuses `desk-run` (`no_authority`). `_authorize_alloc_act` (`:97–110`) stays 100% unchanged: queue/hold/spike mutations require `role:primary`, `role:allocator`, or single-program `program:<P>`; program-scoped ladders (`scope_kind='program'`, R14) require `role:primary` or `program:<P>`; `global`/`crunch_overlay` ladders require `role:primary` alone. Zero blanket grant to `desk-run`.
- **Read-only telemetry (`A2`, `scripts/allocator_telemetry.py`):** `oc.sh allocator telemetry` reads v7 `usage.sqlite` strictly read-only over explicit inclusive/exclusive UTC windows (`seat_rates`, `role_blocks`, `seat_speed`, `program_multipliers`, `program_daily_costs`); zero private tables, zero migrations, zero writes.
- **Running pool attribution (`A6`, `scripts/oc_running_accounts.py`):** `build_running_json` / `accounts_block` / `session_pool` / `pool_map` derive every open session's engine and pool strictly from `Room.open_sessions()` / `Room.session(S)` (feeding `oc.sh view --running --json`).
- **Neon background ban (`scripts/background_seat_policy.py`):** sole home of Dan's 2026-12-07 Neon background ban, reading `config/allocator-providers.json` `background_work` (`standing_roles`, `rows`, `launchers`) plus one-hop parent/source `seat` and `row` from `Room` — zero dedicated database table.
- **OpenRouter cash (`[ap:IS1M0D]` + `A5` `engine/alloc/fillers.py`):** `oc_seat_posture.choose_seat` admits OpenRouter cash routes with `pool='openrouter'` so they reach `F3` `X1`, which enforces Desk D-368's 5-step fail-closed preflight (`read_openrouter_preflight` + `evaluate_openrouter_admission` against `openrouter_min_remaining_usd` in `scripts/.oc_config.json`).
- **Removed/retired (`[ap:95BZJ7]`, `A3`/`A4`, Unit 6 v4):** `scripts/oc_allocator_agent.py`, `scripts/oc_usage_wake.py`, `scripts/chatgpt_readiness.py`, the 6 dropped look tables (`alloc_look_state`, `alloc_actuations`, `alloc_price_runs`, `alloc_price_cells`, `alloc_artifacts`, `alloc_notices`), global-closure and background-session tables, directive-retry payload hashing, recorded spike start state, derived-band tables, and `company_facing` rung tier.
