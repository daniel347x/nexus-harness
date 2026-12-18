# Wall-clock optimizer: `job:oc-optimizer` act-5 sessions, `optimizer_passes`, `J2` X-12 installer, and `Room` reads

**Beacon tags:** `opc-optimizer-clock`, `opc-basic`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [seat allocator](opc-allocator.md) (`opc-allocator`), [program core](opc-program-core.md) (`opc-program-core`), [return loop](opc-return-loop.md) (`opc-return-loop`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/optimizer/{schema,store}.py`, `scripts/oc_optimizer.py`, `scripts/systemd/oc-optimizer.{service,timer}`, `scripts/engine/room.py`, `config/field_ownership.toml`; `9c` and `J2` X-12 `check_timer_registry_for_enable` installer gate applied). Before completion ownership and existing chooser/ladder/background-policy facts verified and corrected against `bbef7641d` (`scripts/oc_optimizer.py`, `scripts/engine/optimizer/store.py`, `scripts/oc_seat_posture.py`, `scripts/oc_seat.py`, `scripts/background_seat_policy.py`, `scripts/engine/neon_gate/store.py`, `config/allocator-providers.json`; no proposed `--ladder` forwarding, single-owner `background_seat_policy` read, or pre-capture Neon-gate repair drawn as live).

The wall-clock optimizer runs strictly on first-class `engine.sqlite3` facts through `Room` and its single declaration table (`optimizer_passes`). Its scheduled systemd unit (`oc-optimizer.{service,timer}`, attested as `job:oc-optimizer`, installed strictly through O9's X-12 `oc_tripwire.check_timer_registry_for_enable` gate in `J2`) runs `oc.sh optimizer once-over`, which launches a programless cross-program once-over session in-process via attested `oc_seat.cmd_quick` (concluding with `oc.sh card --done --covers M-‹n› --close`, not `oc.sh optimizer done`) or closes an overdue (`>= 1h`) once-over and sends an act-2 `optimizer-timed-out:<sid>` notice to `role:primary`. Per-program clock passes (`start --mode clock`, `ANALYST.wallclock`) conclude with `oc.sh optimizer done` then `oc.sh card --done --covers M-‹n› --close`; Tower (`ANALYST.tower`) and side-channel veto (`ANALYST.veto`) sessions write their ruling in their socket, never call `oc.sh optimizer done` (refused `no_authority`), and support warm resume via Core `Mail.send`. Every legacy doorbell sweep, Docket query, Switchboard projection, and timer-wait edge is deleted.

## 1. Scheduled `job:oc-optimizer` (`J2` X-12 gated), `optimizer_passes` declarations, existing chooser/launch seams, and `Room` reads

```mermaid
flowchart TB
    subgraph SCHED["Scheduled System Unit · scripts/systemd/oc-optimizer.{service,timer} (J2 · Dan [ap:ERSQ0A])"]
        TMR["oc-optimizer.{service,timer} (pause-class)<br/>job:oc-optimizer · I-13 acts: own_failure, notice, scheduled_start, close<br/>oc_optimizer.py install gated via X-12 oc_tripwire.check_timer_registry_for_enable (J2)<br/>literal systemd deadline + ExecStopPost="]
    end

    subgraph CLI["Wall-Clock Optimizer CLI · scripts/oc_optimizer.py (BEFORE bbef7641d)"]
        OPS["Lifecycle & Inspection Verbs<br/>once-over (reads Room · >=1h cutoff close + notice · starts cross-program once-over)<br/>start [--mode clock|tower|veto] · resume [--mode tower|veto]<br/>done (--hot-list, --next | --why-file) · skip (--until | --clear)<br/>release (--session, --why-file) · status · digest · install (X-12)<br/>BEFORE chooser: choose_seat(wallclock_optimizers | side_channel_veto)<br/>hardcoded neon_allowed=True (cmd_start) / False (_once_over_seat) · no prefer_quick · no pre-check require_open"]
    end

    subgraph LAUNCH["Quick Launch Owner · scripts/oc_seat.py (BEFORE bbef7641d)"]
        QS["oc_seat.sh quick (subprocess from cmd_start) / oc_seat.cmd_quick (in-process from once-over)<br/>BEFORE receives --agent &lt;chosen&gt; with ladder=None (requested_ladder/rung NULL; can_walk=False)<br/>consults background_seat_policy.neon_allowed (config/allocator-providers.json: ANALYST.*=false -> True)<br/>enforces F3 X1 engine.neon_gate.require_open inside sessions.start"]
    end

    subgraph STORE["engine.sqlite3 · optimizer module (v1) + alloc + neon_gate + Room (I-4)"]
        WR["engine/optimizer/store.py · record_pass_event<br/>sole writer inside Store.write('optimizer')<br/>admits holder (program:&lt;P&gt; | role:primary) or unseated ANALYST.wallclock on done only"]
        TBL[("optimizer_passes (10 cols · 2 optimizer_passes_* indexes)<br/>id · program · kind (done | skip | skip_clear | release)<br/>session · hot_list · next_at · skip_until · why · at · by<br/>(zero scheduling copies · zero defaults · zero FKs)")]
        ROOM["Room (I-4, engine.sqlite3)<br/>Room.optimizer_passes · Room.optimizer_program_summary<br/>Room.programs · Room.open_sessions · Room.sessions_overlapping<br/>Room.allocator · Room.allocator_ladders · Room.neon_gate · Room.seat · Room.session"]
    end

    subgraph SESSIONS["Bounded Optimizer Sessions (U2-P5 Act 5)"]
        CLK["Per-Program Clock Pass (ANALYST.wallclock)<br/>reads Room, digest & hot list<br/>calls oc.sh optimizer done + oc.sh card --done --covers M-n --close"]
        OO["Scheduled Cross-Program Once-Over (job:oc-optimizer · ANALYST.wallclock · program=None)<br/>reads Room open programs & hot lists beneath role:primary socket<br/>ends with oc.sh card --done --covers M-n --close (NOT optimizer done)"]
        TV["Tower (ANALYST.tower) & Side-Channel Veto (ANALYST.veto)<br/>writes cleared|not cleared or pass|fail in socket ## Result<br/>NEVER calls oc.sh optimizer done (refused no_authority)<br/>warm resume via Core Mail.send(kind='steer')"]
    end

    TMR -->|"oc.sh optimizer once-over"| OPS
    OPS -->|"read-only projection, digest & choose_seat"| ROOM
    OPS -->|"BEFORE: --agent &lt;chosen&gt; (ladder=None)"| QS
    QS -->|"F3 X1 require_open & sessions.start"| ROOM
    QS -->|"U2-P5 start"| CLK & OO & TV
    OPS -->|"resume -> Core Mail.send (steer)"| TV
    OPS -->|"done | skip | skip_clear | release"| WR --> TBL --> ROOM
    CLK -->|"oc.sh optimizer done"| WR
    CLK & OO & TV -->|"oc.sh card --done --close"| ROOM
```

## 2. Declaration kinds (`scripts/engine/optimizer/schema.py`), existing chooser/ladder facts (`bbef7641d`), and removed paths (`2a578068a`)

| `optimizer_passes.kind` | Allowed payload constraints (enforced by SQLite `CHECK`) | Caller |
|---|---|---|
| `done` | `skip_until IS NULL` and (`next_at IS NOT NULL` or non-empty `why`); optional `session`, `hot_list` | `oc.sh optimizer done` (`program:<P>`/`role:primary` holder, or unseated `ANALYST.wallclock` for that `program`; Tower/Veto and programless once-over refused `no_authority`) |
| `skip` | `next_at`, `hot_list`, `session` all `NULL`; non-empty `why`; optional `skip_until` | `oc.sh optimizer skip` (`program:<P>` or `role:primary` holder) |
| `skip_clear` | `next_at`, `skip_until`, `hot_list`, `session` all `NULL` | `oc.sh optimizer skip --clear` (`program:<P>` or `role:primary` holder) |
| `release` | `next_at`, `skip_until`, `hot_list` all `NULL`; non-empty `session` and `why` | `oc.sh optimizer release` (`program:<P>` or `role:primary` holder; target `row == ANALYST.wallclock`) |

- **Existing chooser, ladder, and background-policy Before facts (`bbef7641d`, pre-repair):**
  - `scripts/oc_optimizer.py` calls `oc_seat_posture.choose_seat` over `Room.allocator_ladders` (`wallclock_optimizers` for clock/tower/once-over; `side_channel_veto` for `--mode veto`, which is currently unseeded in live `Room.allocator_ladders` where global ladders are owned solely by `role:primary` per `engine/alloc/store.py:1554` and `opc-allocator.md`).
  - Today `cmd_start` hardcodes `neon_allowed=True`, omits `prefer_quick=True`, skips pre-capture `engine.neon_gate.require_open`, and spawns `oc_seat.sh quick --agent <chosen>` without `--ladder`; `_once_over_seat`/`cmd_once_over` hardcode default `neon_allowed=False`, omit `prefer_quick=True`, and invoke in-process `oc_seat.cmd_quick` with `agent=seat["agent"], ladder=None` (leaving `sessions.{requested_ladder, requested_rung}` `NULL` and `can_walk=False`), contradicting the sole declared owner `background_seat_policy.neon_allowed` (`config/allocator-providers.json` `background_work`: `ANALYST.wallclock: false`, `oc_optimizer.fleet: false`, `oc_seat.quick: false` -> `True`).
- **Deleted whole:** legacy 30-minute doorbell sweep, Docket/Switchboard state reads, `rules.clock_passes` projections, `preload_rewrite`, duplicate local unit-registry checks (`J2`), and timer-wait loops.
