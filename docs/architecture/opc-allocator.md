# The seat allocator: the posture reading, the allocator line and the start-side choice

**Beacon tags:** `opc-allocator` (the meters, the decision record and the start-side
choice; also the deterministic look engine) and `opc-allocator-agent` (the standing
allocator role and its scripts). Related: `opc-neon-usage`
([diagram](opc-neon-usage.md)) for Neon's quota evidence, `opc-stores`
([diagram](opc-stores.md)) for the usage ledger the meters read.

**Scope:** how the harness decides which subscription a new seat runs on and when a
program is throttled, as the code runs today. Two halves exist in the code: the
**live path**, a standing allocator agent that reads `oc.sh posture` and records one
allocator line per program, read back by every seat start; and the **deterministic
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
    Line["one allocator line per program<br/>oc.sh steer --allocator --writes<br/>'closed: … · seats: … · why: …'"]
    Record["the program's record:<br/>ConductorState allocator block<br/>(quick: root quick_state.allocator)"]
    Start["every seat start (oc_seat.sh quick, dispatch)"]
    Closed["closed_families: recorded line ∪ last look's state.json"]
    Bands["read_bands: oc_posture --json (about 2 s)"]
    Ladder["read_ladder_policy: the seat-ladders page<br/>→ ladder_policy (ladders, no_chinese, cash_routes)"]
    Step["step_down: DeepSeek request → coldest open pool<br/>(ladder order breaks ties; wall and closed skipped);<br/>else the next open rung"]
    Seat["helper_seat / worker_seat<br/>one 🎛️ line; warns and steps down, never refuses"]
    Background["background_seat_policy.check_launch<br/>standing or background role: Neon refused<br/>independent of posture and ladders"]

    Keeper --> Agent
    Agent --> Posture
    Ledger --> Posture
    Agent --> Queue
    Agent --> Line --> Record
    Start --> Closed
    Record --> Closed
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
program, holds a program, or names seat defaults, and writes that as the line. An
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
    Look["perform_look: join live reads<br/>(statements, ledger, running envelope, prices)"]
    Decide["decide / solve (oc_allocator_plan)"]
    Act["allocator_actuation: format_steer, send_steer,<br/>count_lines, dry_run_start"]
    State[("allocator state.json + journal")]
    Cockpit["oc.sh allocator status (pools cockpit)<br/>why · what-if · replay"]

    Run --> Look --> Decide --> Act
    Look --> State
    State --> Cockpit
```

When no look has run, `state.json` does not exist and only the recorded allocator
line closes families at a start.

## Inputs and outputs

| Component | Reads | Writes |
|---|---|---|
| `oc_posture` | usage ledger, logins, spend, the status page | stdout only |
| `oc_allocator_queue` | Dan's status page, Dan-rules steers | that page's entries (one writer) |
| `oc_allocator_statements` / `oc_allocator_compile` | statements, demand and ladders pages, agent files, `config/allocator-providers.json` | `settings.json`, `statements.json` (last good) |
| `oc_seat_posture` | posture output, the ladders page, the program root and ConductorState | `last-read/` copies, the chosen agent |
| `oc_allocator_loop` (when run) | statements, ledger, prices | `state.json`, journal, steers, cockpit |
