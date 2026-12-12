# The seat allocator: the posture reading, the policy store and the start-side choice

**Beacon tags:** `opc-allocator` (the live path and the deterministic look engine) and
`opc-allocator-agent` (the standing role and its shims). Related:
[Neon quota](opc-neon-usage.md) (`opc-neon-usage`) for Neon's account evidence,
[stores](opc-stores.md) (`opc-stores`) for the usage ledger the meters read,
[data map](opc-data-map.md) (`opc-data-map`) for the `alloc_*` and `msg_*` tables,
[optimizer clock](opc-optimizer-clock.md) (`opc-optimizer-clock`) for the pass that reads
`Room.allocator`, [addressing](opc-addressing.md) (`opc-addressing`) for the Mail address a
steer travels on.

**Scope:** how the harness decides which subscription a new seat runs on and when a
program is throttled, as the code runs today. Two halves: the **live path**, a standing
allocator agent the engine keeper wakes every 50 minutes, its posture reading, the typed
policy it writes through `scripts/engine/alloc/` and the choice every seat start reads back
through `Room.allocator`; and the **deterministic look engine** (`oc.sh allocator run`,
solver, prices, actuation), shipped and tested but running only when invoked or when its
user timer is installed. The Workflowy YAML the live path still reads — Dan's status-page
overlay and the seat-ladders page — is drawn here because a start and a look both read it.
The line survives a Conductor handoff in the ConductorState (`allocator:` block), but that
block is no longer the authority a start checks: the typed store is.

## The live path

```mermaid
flowchart TD
    Keeper["engine keeper (oc-engine.service)<br/>config/standing_roles.toml [role.allocator]:<br/>wake duty every 50 min · grace 65 min · ladder allocator_agent"]
    Agent["the allocator agent (one standing session, Allocator-NNN)<br/>oc_allocator_agent: status · beat · start · stop<br/>(shims onto the engine's seats: holder, number, wake)"]
    Posture["oc.sh posture: build_posture → family_table<br/>each window's room at the 95% aim, 1 h / 6 h burn,<br/>band cold · on line · hot · wall; propose_logins, hold_release"]
    Ledger[("usage.sqlite + meters<br/>(read-only)")]
    Overlay["Dan's status page [ap:153CP4] — the overlay<br/>YAML allocator-queue/2: class · care · hold · words · spikes<br/>read by parse_queue; edited by oc_allocator_queue"]
    Pages["the seat-ladders page [ap:UM3CSW] and the statements pages<br/>seat_ladders/1: ladders by tier, roles, rules, cash_routes"]
    Writer["Allocator.set_policy<br/>whole-row codecs, version CAS, event receipts"]
    Policy[("engine.sqlite3<br/>alloc_program_policy + alloc_look_state<br/>the sole closure authority")]
    Steer["the 🎛️ ALLOCATOR steer<br/>verb · lines · closed · seats · why"]
    Conductor["the program's Conductor<br/>its ConductorState allocator: block<br/>(its own copy of the line, read by successors)"]
    Start["every seat start (oc_seat.sh quick, dispatch)<br/>oc_launch.seed_allocator_policy writes the first policy row"]
    Closed["Room.allocator → closed_families<br/>policy ∪ global look ∪ program look ∪ Neon validation<br/>exact provenance; unknown coverage refuses admission"]
    Bands["read_bands: oc_posture --json --no-view --no-queue (about 2 s)"]
    Ladder["read_ladder_policy: the page live,<br/>else the allocator's cached statements.json<br/>→ ladders, no_chinese, cash_routes"]
    Step["step_down: a DeepSeek request → the coldest open pool<br/>(ladder order breaks ties; wall and closed skipped);<br/>else the next open rung"]
    Seat["helper_seat / worker_seat · choose_seat · pick_standing<br/>the rung selection and its posture warning"]
    Background["background_seat_policy.check_launch<br/>a standing or background role never starts Neon<br/>independent of posture and ladders"]

    Keeper --> Agent
    Agent --> Posture
    Ledger --> Posture
    Overlay --> Posture
    Agent --> Overlay
    Agent --> Writer --> Policy
    Agent -->|"oc.sh steer --allocator (Mail)"| Steer --> Conductor
    Start --> Closed
    Policy --> Closed
    Start --> Bands
    Start --> Ladder
    Pages --> Ladder
    Closed --> Step
    Bands --> Step
    Ladder --> Step
    Step --> Seat
    Seat --> Background
```

The agent's decision is judgement, not a solver: it keeps or closes families for a
program, holds a program, sets a line cap or names role seats, and edits Dan's overlay
through `oc_allocator_queue`, which rewrites one entry at a time by exact live search and
replace and never reformats the page. Its line reaches a program in two pieces: the typed
policy (what a start checks) and the `steer` in Mail (what the Conductor reads, and keeps
in its own `allocator:` block for its successor). A program's launch, resume and seal keep
the overlay in step through the same editor's lifecycle verbs — an entry ensured, a
keep-hold re-dated, an entry removed on seal. A routine run clears only a pause the
allocator itself set; Dan's or a Manager's pause stands.

The posture is measured, not forecast: each fresh account window's line to the 95% aim, its
1-hour and 6-hour burn, the ratio and the band (`cold` under 0.7 · `on line` 0.7–1.3 ·
`hot` over 1.3 · `wall` when every login of a family is within 3 points of its switch
line). Claude's line is its aim less Dan's 10-point daily buffer, a stated `spikes:` entry
lowers it, and a meter older than 15 minutes is unknown — never room, never a band. Neon is
the stated exception: its steady-state meter is hourly by design, so a reading up to 60
minutes old is healthy.

`Room.allocator` is one read of the store plus posture's shared meter-to-family mapping:
the policy's closed families, the global look's hard accounts, the program look's hard
accounts and closed routes, and the Neon validation closure, each with its provenance
label; an unknown meter, absent table or failed validation returns explicit
`unknown_coverage`, and the start refuses instead of admitting. `closed_families` in
`oc_seat_posture` raises on that unreadable answer before any admission: there is no
Workflowy, state-file or last-known-closure fallback.

The start-side reads are advisory except the closure. `read_bands` runs posture as a
subprocess, `read_ladder_policy` reads the ladder page or the allocator's compiled
`statements.json`, and `step_down` takes the coldest open DeepSeek pool, ladder order
breaking ties, skipping walls and closed families; an unknown band never becomes a wall.
An explicit `--model` on a start pins a pool unless the program's line closes it, and
`OC_SEAT_POSTURE=off` skips the check. Company-facing programs exclude Chinese models
through the ladder policy's `rules.no_chinese`. Standing and background launchers
additionally exclude Neon — `check_launch` refuses it for a standing or background role
row or launcher stamp before any launch effect, including programless fleet passes and
helpers of background parents, and `pick_standing`/`choose_seat` skip old Neon rungs. That
is the temporary hard-coded policy, not a standing-agent registry; ordinary program
workers, Conductors and human Manager conversations are unchanged.

`config/claude-crunch.json` is read at use time from the newest published main, and one
of its keys touches a ladder: `claude_crunch.ladders` replaces a named role ladder whole
for the boom and Desk start choices. It never reaches `read_ladder_policy`, so the crunch
does not narrow an ordinary helper's rung list; its `desk_reports_auto`, `memory_seats`
and `sealed_models` switches belong to their own topics.

## The deterministic look engine (installed on demand)

```mermaid
flowchart LR
    Run["oc.sh allocator run<br/>or its 15-minute user timer (timer)"]
    Live["read_live: statements (oc_allocator_statements, else statements.json)<br/>ledger telemetry and prices (allocator_telemetry, allocator_providers)<br/>windows (allocator_windows), Room execution (room_execution)"]
    Problem["build_problem, then demand (oc_allocator_demand)<br/>observe: Room.programs + Room.sessions; planned_running separate, paused honored"]
    Decide["decide (loop) / solve (oc_allocator_plan)<br/>two stages, ties, seat caps, Extras"]
    Grammar["compose_steer — the locked ALLOCATOR grammar<br/>(parse_steer is its exact inverse, tested only)"]
    Act["allocator_actuation: format_steer · send_steer<br/>count_lines · dry_run_start"]
    Journal[("actions.sqlite3 journal + looks/*.json")]
    State[("state.json + cockpit.txt<br/>planning and display only, never closure authority")]
    Policy[("alloc_program_policy + alloc_look_state<br/>sole live closure authority")]
    Mail[("msg_* outbox, one literal (alloc, msg) transaction")]
    Program["the program's Conductor (the steer)"]
    Cockpit["oc.sh allocator status · why · what-if<br/>pools cockpit; correction → allocator_statements"]

    Run --> Live --> Problem --> Decide
    Problem -->|"Allocator.record_look (closures)"| Policy
    Decide --> Grammar --> Act
    Act -->|"Allocator.set_policy_and_notify"| Policy
    Act --> Mail --> Program
    Decide --> Journal
    Decide --> State
    State --> Cockpit
    Policy --> Cockpit
```

Policy and look tables are initialized only by writers. A read uses `Store.reader` and
checks table presence; absent storage or failed validation returns explicit
`unknown_coverage` (CLI exit 5), never an empty closure. An absent policy row on admitted
tables uses active defaults and still includes the global look. Look accounts use
posture's shared meter-to-family mapping, including `openrouter` cash caps; an unknown
meter fails closed rather than closing unrelated families. `oc.sh room allocator set
PROGRAM` patches a policy with optional version CAS and `--source`; `allocator
import-legacy --dry-run|--apply` is a one-time idempotent cutover of the legacy
`allocator:` blocks and the old `state.json`, loud on malformed active YAML, and
steady-state readers never call it.

An acting steer is one commit: `Allocator.set_policy_and_notify` writes the policy row and
`Mail.send(tx=tx)` in one literal `("alloc", "msg")` outbox transaction, behind
`Mail.require_live`, so a failure rolls both tables back and no launcher subprocess, native
message write or post-send policy receipt exists to half-succeed. The look's own record is
`state.json` (mode, allocation, display) and `actions.sqlite3` (the recovery journal, with
`looks/*.json` backfilled once), both under
`~/.local/state/opencode-companion/allocator/` beside `settings.json`, `statements.json`
and `cockpit.txt`; none of them is closure authority. `oc_allocator_cockpit` renders from
the recorded problem and the saved state, `correct` forwards exactly one pin or hold to the
statements writer, and publication to a Workflowy cockpit node happens only when the
statements launcher is asked. `oc.sh allocator check --allocation FILE` re-projects the
allocation in force against fresh meters and running sessions and reports whether a look is
needed (exit 0 nothing, 10 look). `allocator_stability` and `oc_allocator_replay` re-run
saved looks and frozen history; they never act.

The allocator's seat kinds and blocks are registry projections, not local tables: `oc_allocator` resolves a ledger
seat role's solver kind through `oc_stamp.allocator_seat_kind` (the legacy alias, then a row's `ledger_seat_role`
reverse index, then the `row=` argument; `Manager` and `fork / forklift` stay unmapped, so neither enters a
seat-rate band), and `rules.role_block` reads `oc_stamp.allocator_block` for the seven design blocks, audit positions
included. Both read `config/stamp_rows.json` through `scripts/oc_stamp.py`, so a role's kind or block follows the
registry rather than a code edit.

## Inputs and outputs

| Component | Reads | Writes |
|---|---|---|
| `engine/alloc/store.py` (`Allocator`) | `engine.sqlite3` alloc tables, Mail | `alloc_program_policy`, `alloc_look_state`, `msg_*` in one `(alloc, msg)` transaction; never initializes on a read |
| `engine/room.py` (`Room.allocator`) | the alloc tables, posture's meter mapping, Neon validation | nothing |
| `oc_posture` | usage ledger, logins, spend, the status-page overlay | stdout only (its Neon reader may update a scalar-only file cache) |
| `oc_allocator_queue` | Dan's status page [ap:153CP4] (`allocator_queue/2`, `spikes`) | that page's entries, one at a time; lifecycle add/remove; stdout for `show`/`check` |
| `oc_allocator_statements` | the ladders page [ap:UM3CSW], the queue page, the cockpit node, `Room.policy` | those pages by exact-key YAML edits; `settings.json`, `statements.json` (last good) |
| `oc_allocator_compile` | `statements.json` or the pages, agent files, `config/native-quick-workers.json`, `config/allocator-providers.json` (`allocator-providers/2`: `subscription_families`, `providers`, `account_display_order`) | compiled programs and `ladder_policy` (stdout / caller) |
| `oc_allocator_demand` | a compiled problem and its demand report | the caller's per-look copy only |
| `oc_allocator_price` / `oc_allocator_plan` | a priced problem | priced plans, solutions (stdout / JSON) |
| `oc_allocator_loop` | statements (the overlay through them), ledger, prices, Room execution | `alloc_*` through `Allocator`, Mail steers, `state.json`, `actions.sqlite3`, `looks/*.json`, `cockpit.txt` |
| `allocator_actuation` | one decision | the policy row and its Mail message through `Allocator`; no send of its own |
| `oc_allocator_cockpit` | the recorded problem, saved state, compiled statements | stdout; no writes |
| `allocator_status` | usage ledger (ro), running sessions | stdout / JSON, the local cockpit file; nothing else |
| `allocator_telemetry` | the usage ledger | reports; an explicit forecast table only when asked |
| `allocator_windows` | one usage reading | the caller's window list |
| `allocator_providers` | `config/allocator-providers.json` (`allocator-providers/2`; `rules.cash_routes` stays on the ladder problem, never this file) | nothing (per-process `@lru_cache`) |
| `oc_seat_posture` | posture `--json`, the ladder page or compiled `statements.json`, `Room.allocator` | the chosen agent; no closure cache |
| `oc_seat` / `oc_optimizer` / `oc_launch` | `Room.allocator`, bands, ladder policy | the started seat; `seed_allocator_policy` writes one policy row |
| `background_seat_policy` | the launch stamp | nothing; refuses Neon |
| `claude_crunch` | `config/claude-crunch.json` at use time | nothing |
| `oc_allocator_agent` | the engine's seats role (`config/standing_roles.toml`) | the role's holder and wake record |
| `oc_stamp` (the role-code registry) | `config/stamp_rows.json` (standard-library `json`, stat-keyed live reload) | nothing: read-only projections for every consumer above |
