# Seat Allocator: `engine/alloc` v4, `choose_seat` (b1), directives, `X7` seal lift, and `oc-allocator-loop`

**Beacon tags:** `opc-allocator`, `opc-allocator-agent`.
**Related diagrams:** [DeepSeek pool choice](opc-pool-choice.md) (`opc-pool-choice`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [program cards and seal](opc-cards-reports.md) (`opc-cards-reports`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 6 LOCK `[ap:HC042L]` (`6a`/`6d` built, `6c` building), F1+F3 LOCK `[ap:8F4HCI]`, `[ap:PXPIVR]` (`alloc` schema v4 + `alloc_session_background`), and Dan `[ap:IS1M0D]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

The Seat Allocator owns global ladders, per-program queue/hold/policy records, global closures, directives, and the single start-side seat chooser (`choose_seat`). The legacy look engine, derived bands, price/artifact/report/crunch tables, and look-triggered automatic steers are deleted whole; directives are committed strictly by the session holding `role:allocator` (or `role:primary` under `A16`) in one `("alloc", "state")` transaction.

## 1. Allocator writers, `X7`/`R12` store pairs, `choose_seat` (b1), and keep job

```mermaid
flowchart LR
    AH["role:allocator holder (I-3)"] -->|"directive + steer in one ('alloc','state') tx<br/>global closures (U6-P12, R5)"| AL[("engine/alloc (schema v4)<br/>alloc_ladders · alloc_program_policy<br/>alloc_queue · alloc_holds · alloc_directives<br/>alloc_spikes · alloc_global_closures<br/>alloc_session_background")]
    AH -->|"queue · hold · lift · spike (U6-P3)"| AL
    PM["role:primary holder (I-3)"] -->|"ladders · queue · hold · spike<br/>directive & global closures (A16)"| AL
    PS["program:[ap:P] seat (I-3)"] -->|"own program's queue · hold · spike only"| AL

    SL["oc.sh seal & quick-lead --done (Unit 5)<br/>in ('alloc','state') tx via X7"] -->|"Allocator.on_program_sealed<br/>lifts holds & removes queue entries"| AL
    QA["launch · quick · steer · resume · card-done<br/>(Units 2, 4, 5) on ('alloc','state') pair (R12)"] -->|"create/set/remove queue · create_hold ·<br/>release_on_resume inside owning act tx"| AL

    KJ["oc-allocator-loop.{service,timer}<br/>job:oc-allocator-loop (act 1 only; Dan [ap:ERSQ0A])"] -->|"reconcile_step · prune_step<br/>own alloc_* rows only (zero steers)"| AL

    AL -->|"send_steer -> insert_message (I-5)"| MS[("state.messages")]
    AL -->|"Room.program(P, tx) inside alloc write"| RM["Room (I-4)"]
    AL -. "one-way mirror after commit" .-> WF[("Workflowy mirror")]

    SA["Start · helper · fork · adopt acts<br/>(Units 2, 3, 8, 9)"] -->|"choose_seat (U6-P4, b1) +<br/>background_seat_policy.resolve / check_launch"| CS["oc_seat_posture +<br/>background_seat_policy"]
    CS -->|"Room.program · Room.allocator(P) ·<br/>global closures · ladders · sessions.excluded_families ·<br/>alloc_session_background"| RM
    CS -->|"live provider usage read per candidate pool at act<br/>(fail closed; OpenRouter cash closed at C7 [ap:IS1M0D];<br/>R17 Kimi count gate)"| PV["Provider usage endpoints"]
    CS -->|"model_entry · call_families · background_work ·<br/>RB-3 backend_for"| CT["config/allocator-providers.json<br/>agents.toml · models.json"]
```

## 2. Schema v4 and retired allocator artifacts

- **Kept `alloc_*` tables (schema v4, `SCHEMA_CODE_VERSIONS["alloc"] = (4, "kept")` `[ap:PXPIVR]`):** `alloc_ladders`, `alloc_program_policy`, `alloc_queue`, `alloc_holds` (`owner_seat`, `created_by`), `alloc_directives` (`directive_version`, `payload_sha256`, `created_by`, `has_message_body`/`message_body`), `alloc_spikes`, `alloc_global_closures`, `alloc_session_background`.
- **OpenRouter cash (`[ap:IS1M0D]`):** closed at C7 (`cash_route_closed` in force; cash rungs passed over, explicit cash start refused, with optional post-C7 return).
- **Deleted whole:** look engine (`perform_look`, `alloc_look_state`, `read_look`), `alloc_price_runs`, `alloc_artifacts`, `alloc_reports`, `alloc_actuations`, `alloc_notices`, `claude_crunch` config/policy, derived-band tables and readers, `oc.sh allocator run`, and `company_facing` tier defaults.
