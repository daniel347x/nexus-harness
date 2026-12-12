# The wall-clock optimizer clock: accepted work, one clock-pass projection and the API-driven re-arm

**Beacon tags:** `opc-optimizer-clock` (the pass state, the re-arm and the doorbell) and
`opc-basic` (the digest, the seat choice and the once-over). Related:
[allocator](opc-allocator.md) for `Room.allocator` and its closure provenance,
[program core](opc-program-core.md) for the accepted assignment facts and
`rules.clock_passes`, [data map](opc-data-map.md) for the `alloc_*` tables and the
optimizer facts. Source: `scripts/oc_optimizer.py`; producer:
`scripts/engine/meta/{rules,__init__,views}.py`, `scripts/engine/room.py`.

**Scope:** how the wall-clock optimizer (the `clock` mode pass) decides whether a pass is
due, what a finished pass leaves behind, and how a missing state file is seeded once.
The digest and the Tower prompt are unchanged in substance; this page is the clock
census the unit spec calls the first `opc-optimizer-clock` diagram.

## What owns the clock

```mermaid
flowchart TD
    NATIVE["Native sessions (OpenCode, Claude, Neon)<br/>launch stamp: row, program, socket"]
    STEP["Meta.step accepted inputs in each backend transaction<br/>rules.assigns(stamp) → assignment, assignment_at<br/>facts.qualifying_assignments (newest 32 per session)"]
    WORK["rules.qualifying_optimizer_work<br/>program-stamped implementation work only:<br/>no parent, no support socket, no reading place,<br/>doing group or implementers on a leg/root,<br/>not Analyst/Tower/audit/prompt-author/conductor/manager"]
    FACTS["ProgramView.work_facts<br/>qualifying_units (sid:input, at, socket), latest_at,<br/>active_qualifying, coverage complete/partial/unknown"]
    PASSES["rules.clock_passes<br/>Tower birth row, optimizer_mode, retained IDs and<br/>pre-cutover titles excluded first; then ANALYST.wallclock<br/>passes: session, started_at, ended_at, phase, state, socket"]
    CLOCK["ProgramView.clock_passes<br/>passes, latest, running, excluded_towers, coverage"]
    ALLOC["Room.allocator(P)<br/>policy ∪ global look ∪ program look ∪ Neon validation<br/>state, lines_cap, closed families + provenance"]
    ROOM["Room.program(P) nine-key envelope<br/>data: status, holder, records, lifecycle,<br/>work_facts, clock_passes, allocator"]
    OPT["oc_optimizer.program_facts (one Room read)<br/>declared status at open_work=False"]
    TIMING["pass_timing: paused · running · finished · skipped ·<br/>none · due · later · unknown"]
    STATE[("wallclock-state/2<br/>PROGRAMS/‹core›.json<br/>mutate_state: fcntl.flock + atomic replace")]
    DOOR["doorbell (sweep, every 30 min)<br/>live holder, accepted work in the last 30 min,<br/>Room.allocator readable and not paused/stopped/halted"]

    NATIVE --> STEP --> WORK --> FACTS --> ROOM
    NATIVE --> PASSES --> CLOCK --> ROOM
    ALLOC --> ROOM
    ROOM --> OPT
    OPT --> TIMING
    STATE --> TIMING
    TIMING --> DOOR
    DOOR -->|"ring / inbox"| STATE
```

The optimizer reads none of this privately. `program_facts` makes one
`Room.open().program(P, index_only=True)` call and consumes `work_facts`, `clock_passes`,
`allocator`, Room's `coverage`, and Room's `records`/`lifecycle` (the program's own
record status at `open_work=False`, `declared`). There is no `oc_meta.open_meta`, no
ConductorState/`quick_state` allocator scan, no native host occupancy read and no
state-file pass scan. An unreadable Room answer is `error`, never a guess.

W1-F3 makes the fleet read and the policy read equally direct: `oc_optimizer.running_programs`
runs in-process over SQLite with zero threads, `_bounded` and `ThreadPoolExecutor` are deleted,
and a fresh host probe is the daemon-thread `oc_common.call_bounded` (a timed-out child raises
`TimeoutError` and exits `0` in under two seconds without an `atexit` hang). `program_facts`
also exposes `conductor.unknown_reason` (the four typed Room reasons), and `_records` reads the
program's `kind`/`policy`/`stage_config_handle` through `Room.policy(P)` — no root policy
fence, no seed StageConfiguration and no `quick_policy` fallback.

## The re-arm rule

A clock pass starts with a snapshot of the work it assessed
(`last_start.assessed_work_ids` and `assessed_coverage`; `None`/`unknown` when
`work_facts.coverage` is not `complete`). A suppressed `done --next none` re-arms
from accepted work alone, never from a Tower flight. A numeric `done.next` keeps the
pass's explicit requested schedule.

| Order | Reading | State |
|---|---|---|
| 1 | Room unreadable, or Program Core's status `UNKNOWN` | `unknown` |
| 2 | Program Core paused, or typed allocator paused/stopped/halted/zero lines | `paused` |
| 3 | A running clock pass (`clock_passes`, never a Tower, operator release filtered) | `running` |
| 4 | The program's own record says done/halted/sealed (`finished_reason`) | `finished` |
| 5 | An active `skip` (until a time or until done) | `skipped` |
| 6 | Finished `none`, coverage not `complete` or no assessed snapshot and no done end | `unknown` |
| 7 | Finished `none`; uncovered work empty | `none` |
| 8 | Finished `none`; uncovered work | `due` / `later` at `min(uncovered.at) + 2 h` |
| 9 | Finished pass with an explicit numeric next | `due` / `later` at that timestamp |
| 10 | No pass at all; coverage `complete` and accepted work non-empty | first due at `min(at) + 2 h` |
| 11 | No pass at all; no accepted work or partial/unknown coverage | `unknown` |
| 12 | A last pass that ended without `done` | 2 h after its sourced end |

**Uncovered work** is the accepted `qualifying_units` the pass did not assess:
by ID for a `wallclock-state/2` start snapshot; for an untouched legacy
`wallclock-state/1` record (and a backfilled `/2` with no snapshot) by
`u.at > done.at`. The anchor is `min(uncovered.at)`, so later worker starts or
follow-ups never shift a due time forward; a new earlier unit may move it earlier. No
uncovered work is `none` even after later Tower flights, and new accepted work
re-arms it. This suppression check precedes an explicit next and the ended-pass cadence.

`wallclock-state/2` is one JSON per program at
`~/.local/state/opencode-companion/optimizer/programs/‹core›.json`:

```python
{
  "schema": "wallclock-state/2", "program": "[ap:CORE]", "updated": float,
  "last_start": {"at", "session", "socket", "agent", "digest", "mode": "clock",
                 "assessed_work_ids": list[str] | None,
                 "assessed_coverage": "complete" | "unknown"} | None,
  "last_done": {"at", "session", "next": float | None, "none": bool, "why": str | None,
                "hot_list", "assessed_work_ids", "assessed_coverage"} | None,
  "history": [/* newest 20 clock-pass starts */],
  "tower_history": [/* newest 20 Tower session IDs, never dicts */],
  "skip": {"at", "until", "until_done", "why", "session"} | None,
  "releases": {"‹sid›": {"at", "why", "read"}},
  "reminders": dict,
}
```

Every writer (`start`, `done`, `skip`, `release`, `sweep`, `backfill-state`) is one
`mutate_state(program, fn)`: `fcntl.flock` on `PROGRAMS/‹core›.lock`, read, `fn`, then a
temporary file and one `os.replace`. `done` additionally applies the pass-session CAS:
the caller's own start, or a history start the caller owns that no newer start and no
later skip has superseded; otherwise it refuses with exit 2 and writes nothing. The
written record copies the start's assessed snapshot and never stores the string `"none"`
in `next`; a legacy string `"none"` or any other non-numeric `next` normalizes to
`None` on read.

## Tower flights are never clock passes

`start --mode tower` births the seat with the distinct `ANALYST.tower` row (plus the
background role `the tower`, so the Neon exclusion reads it) and records only the
session ID in `tower_history`. `rules.clock_passes` excludes a session by its birth row,
an `optimizer_mode: tower` stamp, a retained Tower ID, or the pre-cutover title prefix
`⚡ QUICK · THE TOWER ·` (including the exact native program-seat wrapper) — before any pass is selected. The optimizer never reclassifies
a session locally; it reads `excluded_towers`. Both Tower forms therefore never anchor
`last`, never hold the slot and never reset clock cadence, and the Tower prompt never
asks for `oc.sh optimizer done`.

Both rows and their reply policy are registry entries, not code: `config/stamp_rows.json` (through
`scripts/oc_stamp.py`) owns `ANALYST.wallclock` — the clock pass, `reply_to_program` true — and `ANALYST.tower` —
architecture clearance, `reply_to_program` false. `rules.clock_passes` separates them by those exact row codes on a
launch stamp the producer validated against `oc_stamp.ROWS`, never by a local table or a title.

## The one-time backfill

`oc.sh optimizer backfill-state [--dry-run | --apply]` seeds a missing file for every
running program (or `--program`), once and idempotently (a present file, or a pass state
that appears mid-write, is never overwritten):

- `last_start` only from `clock_passes.running` (assessed snapshot `None`/`unknown`;
  it cannot be reconstructed).
- `tower_history` only from `clock_passes.excluded_towers`, bounded to 20.
- `last_done` only when the program's `🏎️ Wall-clock hot list` carries a
  `wallclock-hotlist/1` header whose `pass` matches a projected clock pass; the end is
  `window.until`, else `window.as_of`, else `as_of`; the handle is the hot list's.
- `next_check` is typed, never compared as text:

| `next_check` | `last_done` |
|---|---|
| case-insensitive `none` | `next=None`, `none=True`, `why` = the header's `reason`/`why` if present |
| a valid ISO timestamp or positive epoch | `next` = UTC epoch float, `none=False` |
| absent, null, a duration or anything unparseable | `next=None`, `none=False`, `why=None` |

Unsourced fields (`skip`, `releases`, `history` without a running start) stay empty.
The hot list itself is never rewritten; steady-state reads never call the backfill.

## What the doorbell may act on

The sweep rings only a program Room reads `running`, whose holder is `live` with a known
phase, whose accepted work landed in the last 30 minutes (or is active now), whose pass
is due and 30 minutes past due. Before sending it reads `Room.allocator` once: a typed
`paused`/`stopped`/`halted` state or `lines_cap == 0` holds the reminder, and unreadable
allocator authority holds it too (never an empty closure). Reminder state is written
through `mutate_state`; the one-per-2-hour period and the single inbox notice are
unchanged.

## Invariants checked in tests

- The same session's follow-up re-arms a `none`; later work re-arms a typed
  backfilled `none`; the anchor stays on the earliest uncovered unit.
- Incomplete work coverage or a missing assessed snapshot and end is `unknown`; the
  exact precedence (paused, running, finished record, skip) holds.
- Towers never become `last` or a due anchor; helpers, Conductors, support and
  programless work never enter `work_facts` (producer tests).
- Concurrent `mutate_state` writers lose no updates; `done` refuses a superseded pass.
- Zero `oc_optimizer` scheduling hooks in `scripts/oc_seat.py`, and no direct Meta,
  YAML or runtime-adapter import in `scripts/oc_optimizer.py`.

Sources: `scripts/oc_optimizer.py:program_facts,pass_timing,mutate_state,cmd_start,cmd_done,cmd_skip,cmd_release,sweep,backfill_state,doorbell`;
`scripts/engine/meta/rules.py:qualifying_optimizer_work,clock_passes,program_status`;
`scripts/engine/meta/__init__.py:Meta._plan,_program_view`; `scripts/engine/meta/views.py:ProgramView`;
`scripts/engine/room.py:Room.program,allocator`; `scripts/oc_stamp.py:ROWS`;
`config/stamp_rows.json:ANALYST.wallclock,ANALYST.tower`.
