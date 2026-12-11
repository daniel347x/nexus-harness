# The seat allocator: the posture reading, the allocator line and the start-side choice

**Beacon tags:** `opc-allocator` (the meters, the decision record and the start-side
choice; also the deterministic look engine) and `opc-allocator-agent` (the standing
allocator role and its scripts). Related: `opc-neon-usage`
([diagram](opc-neon-usage.md)) for Neon's quota evidence, `opc-stores`
([diagram](opc-stores.md)) for the usage ledger the meters read.

**Scope:** how the harness decides which subscription a new seat runs on and when a
program is throttled, as the code runs today. Two halves exist in the code: the
**live path**, a standing allocator agent that reads `oc.sh posture` and writes typed
SQLite policy, projected through `Room.allocator`; and the **deterministic
look engine** (`oc.sh allocator run`, solver, prices, actuation), which is shipped and
tested but runs only when invoked or when its user timer is installed.

## The live path

```mermaid
flowchart TD
    Keeper["engine keeper (oc-engine.service)<br/>[role.allocator] in config/standing_roles.toml:<br/>duty 'wake' every 50 min"]
    Agent["the allocator agent (one standing session)<br/>oc_allocator_agent: status · beat · start · stop<br/>(shims onto the engine's Seats)"]
    Posture["oc.sh posture: build_posture → family_table<br/>room, line at the 95% aim, 1 h / 6 h burn,<br/>band cold · on line · hot · wall;<br/>propose_logins, hold_release"]
    Ledger[("usage.sqlite + meters<br/>(read-only)")]
    Queue["Dan's status page<br/>oc_allocator_queue edit / check"]
    Line["Allocator.set_policy / record_look<br/>whole-row codecs, version CAS and event receipts"]
    Policy[("engine.sqlite3<br/>alloc_program_policy + alloc_look_state")]
    Record["ConductorState / quick_state allocator block<br/>display-only one-way mirror"]
    Start["every seat start (oc_seat.sh quick, dispatch)"]
    Closed["Room.allocator → closed_families<br/>policy ∪ global look ∪ program look ∪ Neon validation<br/>exact provenance; unknown coverage refuses admission"]
    Bands["read_bands: oc_posture --json (about 2 s)"]
    Ladder["read_ladder_policy: the seat-ladders page<br/>→ ladder_policy (ladders, no_chinese, cash_routes)"]
    Step["step_down: DeepSeek request → coldest open pool<br/>(ladder order breaks ties; wall and closed skipped);<br/>else the next open rung"]
    Seat["helper_seat / worker_seat<br/>existing rung selection and posture warning<br/>typed closures bind; unread authority refuses"]
    Background["background_seat_policy.check_launch<br/>standing or background role: Neon refused<br/>independent of posture and ladders"]

    Keeper --> Agent
    Agent --> Posture
    Ledger --> Posture
    Agent --> Queue
    Agent --> Line --> Policy
    Line -.-> Record
    Start --> Closed
    Policy --> Closed
    Start --> Bands
    Posture -.-> Bands
    Start --> Ladder
    Closed --> Step
    Bands --> Step
    Ladder --> Step
    Step --> Seat
    Seat --> Background
```

The agent's decision is judgement, not a solver: it keeps or closes families for a
program, holds a program, or names seat defaults, and writes it through `Allocator`. An
explicit `--model` on a start pins a pool unless the program's line closes it.
Company-facing programs exclude Chinese models through the ladder policy.
Standing/background launchers additionally exclude Neon, including programless fleet passes and helpers of
background parents. `pick_standing`, optimizer selection and boom selection skip old Neon rungs; shared launch
admission refuses explicit overrides and retained background resume/load attempts. This is the temporary
hard-coded policy, not the later standing-agent registry. Ordinary program workers and Conductors are unchanged.

## The deterministic look engine (installed on demand)

```mermaid
flowchart LR
    Run["oc.sh allocator run<br/>or its 15-minute user timer (timer)"]
    Look["perform_look: statements, ledger, prices<br/>observe: Room.programs + Room.sessions(running=True)<br/>actual execution separate from planned_running; paused honored"]
    Decide["decide / solve (oc_allocator_plan)"]
    Act["allocator_actuation: format_steer, send_steer,<br/>count_lines, dry_run_start"]
    State[("allocator state.json + journal<br/>planning and display only, never closure authority")]
    Policy[("alloc_program_policy + alloc_look_state<br/>sole live closure authority")]
    Cockpit["oc.sh allocator status (pools cockpit)<br/>why · what-if · replay"]

    Run --> Look --> Decide --> Act
    Look -->|"Allocator.record_look"| Policy
    Act -->|"Allocator.set_policy"| Policy
    Look --> State
    State --> Cockpit
```

Policy and look tables are initialized only by writers. A read uses `Store.reader`
and checks table presence; absent storage or failed validation returns explicit
`unknown_coverage` (CLI exit 5), never an empty closure. An absent policy row on
admitted tables uses active defaults and still includes the global look.
Look accounts use posture's shared meter-to-family mapping, including `openrouter`
cash caps; an unknown meter fails closed rather than closing unrelated families.
`oc.sh room allocator set PROGRAM` patches a policy with optional version CAS.
`allocator import-legacy --dry-run|--apply` is a one-time idempotent cutover, loud
on malformed active YAML; steady-state readers never call it. See
[optimizer clock](opc-optimizer-clock.md) for accepted work and cadence.

The allocator's seat kinds and blocks are registry projections, not local tables: `oc_allocator` resolves a ledger
seat role's solver kind through `oc_stamp.allocator_seat_kind` (the legacy alias, then a row's `ledger_seat_role`
reverse index, then the `row=` argument; `Manager` and `fork / forklift` stay unmapped, so neither enters a
seat-rate band), and `rules.role_block` reads `oc_stamp.allocator_block` for the seven design blocks, audit positions
included. Both read `config/stamp_rows.json` through `scripts/oc_stamp.py`, so a role's kind or block follows the
registry rather than a code edit.

## Inputs and outputs

| Component | Reads | Writes |
|---|---|---|
| `oc_posture` | usage ledger, logins, spend, the status page | stdout only |
| `oc_allocator_queue` | Dan's status page, Dan-rules steers | that page's entries (one writer) |
| `oc_allocator_statements` / `oc_allocator_compile` | statements, demand and ladders pages, agent files, `config/allocator-providers.json` | `settings.json`, `statements.json` (last good) |
| `oc_seat_posture` | posture output, ladder page or compiled ladder cache, `Room.allocator` | the chosen agent; no closure cache |
| `oc_allocator_loop` (when run) | statements, ledger, prices, Room execution | `alloc_*` through `Allocator`, planning `state.json`, journal, display mirrors |
| `oc_stamp` (the role-code registry) | `config/stamp_rows.json` (standard-library `json`, stat-keyed live reload) | nothing: read-only projections for every consumer above |
