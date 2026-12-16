# Seat Allocator: `engine/alloc` v4, `A1` directives, `A5` `X1`/`X7` fillers, and `choose_seat`

**Beacon tags:** `opc-allocator`, `opc-allocator-agent`.
**Related diagrams:** [DeepSeek pool choice](opc-pool-choice.md) (`opc-pool-choice`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [program cards and seal](opc-cards-reports.md) (`opc-cards-reports`).
**Status:** Reconciled against joined `346e1db56` source (`scripts/engine/alloc/{schema,store,fillers}.py` v4 floors 4/4, `scripts/oc_allocator.py`, `scripts/allocator_actuation.py`, `scripts/allocator_providers.py`, `scripts/background_seat_policy.py`, `scripts/oc_seat_posture.py`, `config/allocator-providers.json`; `[ap:95BZJ7]` removals applied). Consumer-pending for `10d`: `A2`/`A3`/`A4` provider/telemetry/loop client updates.

The Seat Allocator owns 11 kept tables in `engine.sqlite3` (`alloc` schema v4, floors 4/4, zero DDL defaults), per-program queue/hold/policy/ladder/spike/directive records, the `F3` executable `X1`/`X7` fillers, and the single start-side seat chooser (`choose_seat`). Legacy look/price/artifact/report/actuation/notice/crunch tables, global-closure tables, dedicated background-session tables, directive-retry payload hashing, and recorded spike starts (`[ap:95BZJ7]`) are removed.

## 1. Allocator writers, `("alloc", "state")` compositions, `F3` `X1`/`X7` fillers, and `choose_seat`

```mermaid
flowchart LR
    AH["role:allocator holder (I-3)"] -->|"oc_allocator + allocator_actuation (A1)<br/>directive + steer in one ('alloc','state') tx<br/>queue · hold · lift · spike · ladders"| AL[("engine/alloc (schema v4 · 11 tables)<br/>alloc_program_policy · alloc_queue<br/>alloc_holds · alloc_hold_blockers<br/>alloc_spikes (pending|late|expired)<br/>alloc_spike_programs · alloc_spike_families<br/>alloc_ladders · alloc_ladder_rungs<br/>alloc_directives · alloc_directive_seats")]
    PM["role:primary holder (I-3)"] -->|"ladders · queue · hold · spike · directive"| AL
    PS["program:[ap:P] seat (I-3)"] -->|"own program's queue · hold · spike only"| AL

    SL["oc.sh seal & quick-lead --done (Unit 5)<br/>in seal ('alloc','state',...) tx via F3 X7"] -->|"Allocator.on_program_sealed<br/>lifts holds & removes queue entries"| AL
    QA["launch · quick · steer · resume · card-done<br/>on ('alloc','state') composition"] -->|"create/set/remove queue · create_hold ·<br/>release_on_resume inside owning act tx"| AL

    KJ["oc-allocator-loop.{service,timer}<br/>job:oc-allocator-loop (act 1 only; Dan [ap:ERSQ0A])<br/>(A2/A4 loop client pending 10d)"] -->|"reconcile_step · prune_step<br/>own alloc_* rows only (zero steers)"| AL

    AL -->|"allocator_actuation.send_steer -> Mail.send (I-5)"| MS[("state.messages")]
    AL -->|"Room.program(P, tx) inside alloc write"| RM["Room (I-4)"]
    AL -. "one-way mirror after commit" .-> WF[("Workflowy mirror")]

    SA["Start · helper · fork · adopt acts<br/>+ F3 X1 gate & record (engine/alloc/fillers.py)"] -->|"choose_seat (b1) +<br/>background_seat_policy.check_launch (R7)"| CS["oc_seat_posture +<br/>background_seat_policy"]
    CS -->|"Room.program · Room.allocator(P) ·<br/>ladders · one-hop parent/source seat & row"| RM
    SA -->|"F3 X1 gate: Neon -> neon_gate.require_open;<br/>OpenCode -> Desk D-368 OpenRouter preflight +<br/>Kimi R17 pool_start_gate (pool_at_limit)"| F3["engine/alloc/fillers.py (A5)<br/>X1 record writes immutable<br/>sessions.{pool,pool_read} only"]
    CS -->|"live provider usage read per candidate pool at act<br/>(OpenRouter cash closed at C7 [ap:IS1M0D];<br/>A3/A4 meter adapters pending 10d)"| PV["Provider usage endpoints"]
    CS -->|"model_entry · call_families · background_work ·<br/>pool_start_gate"| CT["config/allocator-providers.json<br/>scripts/.oc_config.json"]
```

## 2. Schema v4 (11 kept tables) and removed mechanisms

- **Exact 11 kept `alloc_*` tables (`SCHEMA_CODE_VERSIONS["alloc"] = (4, "kept")`, `scripts/engine/alloc/schema.py`):** `alloc_program_policy`, `alloc_queue` (`demand_lines`, `share`), `alloc_holds` (`owner_seat`, `created_by`), `alloc_hold_blockers`, `alloc_spikes` (`state IN ('pending', 'late', 'expired')`), `alloc_spike_programs`, `alloc_spike_families`, `alloc_ladders`, `alloc_ladder_rungs` (`tier IN ('preferred', 'acceptable', 'last_resort')`), `alloc_directives` (`directive_version`, `message_id`, `has_line_summary`/`line_summary`, `has_message_body`/`message_body`), `alloc_directive_seats`.
- **Neon background ban (`scripts/background_seat_policy.py`, Desk D-728):** sole home of Dan's 2026-12-07 Neon ban, reading `config/allocator-providers.json` `background_work` (`standing_roles`, `rows`, `launchers`) plus one-hop parent/source `seat` and `row` from `Room` — zero dedicated database table.
- **OpenRouter cash (`[ap:IS1M0D]` + `A5` `engine/alloc/fillers.py`):** closed at C7 in `oc_seat_posture.choose_seat` (`cash_route_closed`); if OpenRouter is ever admitted post-C7, `F3` `X1` enforces Desk D-368's 5-step fail-closed preflight (`read_openrouter_preflight` + `evaluate_openrouter_admission` against `openrouter_min_remaining_usd` in `scripts/.oc_config.json`).
- **Removed/retired (`[ap:95BZJ7]`, Unit 6 v4):** the 6 dropped look tables (`alloc_look_state`, `alloc_actuations`, `alloc_price_runs`, `alloc_price_cells`, `alloc_artifacts`, `alloc_notices`), global-closure and background-session tables, directive-retry payload hashing, recorded spike start state, derived-band tables, and `company_facing` rung tier.
