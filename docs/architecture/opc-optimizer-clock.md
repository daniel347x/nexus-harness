# Wall-clock optimizer: `job:oc-optimizer` act-5 sessions, `optimizer_passes`, `J2` X-12 installer, and `Room` reads

**Beacon tags:** `opc-optimizer-clock`, `opc-basic`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [seat allocator](opc-allocator.md) (`opc-allocator`), [program core](opc-program-core.md) (`opc-program-core`), [return loop](opc-return-loop.md) (`opc-return-loop`).
**Status:** Authority, typed Contract C receipt, Option 4A warm-resume, and held-seat ring edges updated in place for Authority Track 2 (`[ap:5PS34L]` rev 6, Pieces 4 & 5 + Tower `[ap:ACZQ0D]` T-1) across `scripts/oc_optimizer.py`, `scripts/engine/optimizer/store.py`, `scripts/oc_receipt.py`, `scripts/oc_seat.py`, `scripts/oc_ring.py`, and `scripts/engine/state/sessions.py`; chooser, background-policy, gate, and exact resolved qualified `--ladder` (`SeatChoice.ladder`) forwarding updated in place for `[ap:KTMN9J]` rev 3 Stage 2 (`scripts/oc_optimizer.py`: sole `background_seat_policy.neon_allowed`, conditional pre-capture `engine.neon_gate.require_open`, `choose_seat(..., prefer_quick=True)`, and `--ladder` pass-through to `oc_seat.sh quick` / `oc_seat.cmd_quick`).

The wall-clock optimizer runs strictly on first-class `engine.sqlite3` facts through `Room` and its single declaration table (`optimizer_passes`). Its scheduled systemd unit (`oc-optimizer.{service,timer}`, attested as `job:oc-optimizer`, installed strictly through O9's X-12 `oc_tripwire.check_timer_registry_for_enable` gate in `J2`) runs `oc.sh optimizer once-over`, which launches a programless cross-program once-over session in-process via attested `oc_seat.cmd_quick` (concluding with `oc.sh card --done --covers M-‹n› --close`, not `oc.sh optimizer done`) or closes an overdue (`>= 1h`) once-over and sends an act-2 `optimizer-timed-out:<sid>` notice to `role:primary`. All three optimizer authority gates (`_require_holder` snapshot preflight, `record_pass_event` in `Store.write('optimizer')`, and `resume_seat` in `Store.write('state')`) delegate to ONE core predicate `sessions.holds_program_authority(..., allow_desk_run=True, allow_role_desk=False)` (admitting `program:<P>`, `role:primary`, and attested open non-legacy `desk-run` while excluding standing `role:desk`). Per-program clock passes (`start --mode clock`, `ANALYST.wallclock`, strictly `close_on_done=1`, never `--keep-open`) conclude with `oc.sh optimizer done` then `oc.sh card --done --covers M-‹n› --close`; Tower (`ANALYST.tower`) and side-channel veto (`ANALYST.veto`) seats start with `--keep-open` (`close_on_done=0`, Option 4A) so multi-round warm resume works after Round 1 done, return typed Contract C `(message_id, ring_id, ring_to)` receipts with zero stdout scraping, never call `oc.sh optimizer done` (refused `no_authority`), and warm-resume via atomic authority-checked `resume_seat` (`Store.write('state')`: `check_caller` + `holds_program_authority` -> steer + `covered:<mid>` ring to `sessions.waiter_address_for(caller_row)` with exact `oc_ring` parity). Blocking-pass refusal and `--dry-run` omit ring hints. Every legacy doorbell sweep, Docket query, Switchboard projection, and timer-wait edge is deleted.

## 1. Scheduled `job:oc-optimizer` (`J2` X-12 gated), `optimizer_passes` declarations, real-owner chooser/launch seams, and `Room` reads

```mermaid
flowchart TB
    subgraph SCHED["Scheduled System Unit · scripts/systemd/oc-optimizer.{service,timer} (J2 · Dan [ap:ERSQ0A])"]
        TMR["oc-optimizer.{service,timer} (pause-class)<br/>job:oc-optimizer · I-13 acts: own_failure, notice, scheduled_start, close<br/>oc_optimizer.py install gated via X-12 oc_tripwire.check_timer_registry_for_enable (J2)<br/>literal systemd deadline + ExecStopPost="]
    end

    subgraph CLI["Wall-Clock Optimizer CLI · scripts/oc_optimizer.py"]
        OPS["Lifecycle & Inspection Verbs<br/>once-over (reads Room · >=1h cutoff close + notice · starts cross-program once-over)<br/>start [--mode clock|tower|veto] (preflight via core sessions.check_program_authority_snapshot;<br/>Option 4A --keep-open on tower|veto ONLY, ANALYST.wallclock strictly close_on_done=1;<br/>reads typed Contract C message_id/ring_id/ring_to receipt; omits ring hint on blocking refusal & dry-run)<br/>resume [--mode tower|veto] (in-tx check_caller + core sessions.holds_program_authority<br/>-> atomic steer + covered:mid ring to sessions.waiter_address_for)<br/>done (--hot-list, --next | --why-file) · skip (--until | --clear) · release · status · digest · install (X-12)<br/>pre-check (start & once-over): sole background_seat_policy.neon_allowed<br/>+ conditional engine.neon_gate.require_open + choose_seat(..., prefer_quick=True)"]
    end

    subgraph LAUNCH["Single Quick Launch & Walk Owner · scripts/oc_seat.py + scripts/oc_receipt.py"]
        QS["oc_seat.sh quick (subprocess from cmd_start) / oc_seat.cmd_quick (in-process from once-over)<br/>--ladder &lt;resolved SeatChoice.ladder&gt; --row ANALYST.{wallclock|tower|veto} [--keep-open on tower|veto]<br/>auto-rings core sessions.waiter_address_for(caller_row) (held seat or caller id; oc_ring key parity)<br/>emits typed 18-field Contract C receipt (message_id, ring_id, ring_to)<br/>sole background_seat_policy.neon_allowed + _walk_choose_seat_and_start (prefer_quick=True · F3 X1 require_open)<br/>stamps exact sessions.{requested_ladder, requested_rung}"]
    end

    subgraph STORE["engine.sqlite3 · optimizer module (v1) + state + desk + alloc + neon_gate + Room (I-4)"]
        AUTH["Core Authority & Waiter Owner · scripts/engine/state/sessions.py<br/>holds_program_authority(allow_desk_run=True, allow_role_desk=False) via Room.desk_open_run_for_session<br/>waiter_address_for(caller_row) (shared by oc_ring, oc_seat, oc_optimizer.resume_seat)"]
        WR["engine/optimizer/store.py · record_pass_event<br/>sole writer inside Store.write('optimizer')<br/>delegates to core sessions.holds_program_authority(allow_desk_run=True, allow_role_desk=False)<br/>(admits program:&lt;P&gt; | role:primary | attested open desk-run; excludes role:desk; keeps ANALYST.wallclock on done)"]
        TBL[("optimizer_passes (10 cols · 2 optimizer_passes_* indexes)<br/>id · program · kind (done | skip | skip_clear | release)<br/>session · hot_list · next_at · skip_until · why · at · by<br/>(zero scheduling copies · zero defaults · zero FKs)")]
        ROOM["Room (I-4, engine.sqlite3)<br/>Room.optimizer_passes · Room.optimizer_program_summary · Room.desk_open_run_for_session<br/>Room.programs · Room.open_sessions · Room.sessions_overlapping<br/>Room.allocator · Room.allocator_ladders · Room.neon_gate · Room.seat · Room.session"]
    end

    subgraph SESSIONS["Bounded Optimizer Sessions (U2-P5 Act 5)"]
        CLK["Per-Program Clock Pass (ANALYST.wallclock · close_on_done=1)<br/>reads Room, digest & hot list<br/>calls oc.sh optimizer done + oc.sh card --done --covers M-n --close"]
        OO["Scheduled Cross-Program Once-Over (job:oc-optimizer · ANALYST.wallclock · program=None)<br/>reads Room open programs & hot lists beneath role:primary socket<br/>ends with oc.sh card --done --covers M-n --close (NOT optimizer done)"]
        TV["Tower (ANALYST.tower) & Side-Channel Veto (ANALYST.veto) · --keep-open (Option 4A)<br/>writes cleared|not cleared or pass|fail in socket ## Result · explicit seat close after clearance<br/>NEVER calls oc.sh optimizer done (refused no_authority)<br/>warm resume via atomic authority-checked Store.write('state') steer + completion ring"]
    end

    TMR -->|"oc.sh optimizer once-over"| OPS
    OPS -->|"read-only projection, digest & pre-check"| ROOM
    OPS -->|"preflight, resume_seat in-tx authority & waiter"| AUTH
    OPS -->|"--ladder launch (or --agent override) · --keep-open (tower|veto)"| QS
    QS -->|"typed Contract C receipt (message_id, ring_id, ring_to)"| OPS
    QS -->|"waiter_address_for auto-ring"| AUTH
    QS -->|"F3 X1 require_open & sessions.start"| ROOM
    QS -->|"U2-P5 start"| CLK & OO & TV
    OPS -->|"resume_seat -> Store.write('state'): holds_program_authority + steer + ring"| TV
    OPS -->|"done | skip | skip_clear | release"| WR --> AUTH
    WR --> TBL --> ROOM
    CLK -->|"oc.sh optimizer done"| WR
    CLK & OO -->|"oc.sh card --done --close"| ROOM
    TV -->|"oc.sh card --done (warm) · oc.sh seat close when finished"| ROOM
```
The hourly idle-park unit beside the optimizer, and the split between optimizer status and active cutoffs (close spec `[ap:8A9S5O]` rev 14):

```mermaid
flowchart LR
    UNIT["oc-park.service · hourly<br/>actor job:oc-park · act idle_park<br/>required park.idle_s >= 3600; no guessed default"] -->|"phase 1; warm_bases(active_after=now) excluded"| ACTIVE["Room.active_sessions"]
    UNIT -->|"phase 2"| PARKED["Room.parked_sessions(reason='idle')"]
    ACTIVE -->|"idle_at eligible + bound exact idle-turn proof"| PARK["sessions.park"] --> STOP["existing stop"]
    PARKED -->|"g alive or undrained; no park rewrite/flag clear"| RETRY["existing attested stop retry"] --> STOP
    STATUS["oc_optimizer status + open inventories"] --> LOGICAL["Room.open_sessions logical-open"] --> TV["idle Tower/veto visible and warm-resumable"]
    START["cmd_start / program_status / cmd_resume"] --> CLOSED["everyday treated like set close; idle not closed"]
    CUTOFF["daily/seat/optimizer cutoffs and caps"] --> ACTIVE
```


## 2. Declaration kinds (`scripts/engine/optimizer/schema.py`), real-owner chooser/ladder wiring, and removed paths (`2a578068a`)

| `optimizer_passes.kind` | Allowed payload constraints (enforced by SQLite `CHECK`) | Caller |
|---|---|---|
| `done` | `skip_until IS NULL` and (`next_at IS NOT NULL` or non-empty `why`); optional `session`, `hot_list` | `oc.sh optimizer done` (`program:<P>`, `role:primary`, or attested active `desk-run`, or unseated `ANALYST.wallclock` for that `program`; standing `role:desk`, Tower/Veto, and programless once-over refused `no_authority`) |
| `skip` | `next_at`, `hot_list`, `session` all `NULL`; non-empty `why`; optional `skip_until` | `oc.sh optimizer skip` (`program:<P>`, `role:primary`, or attested active `desk-run`; standing `role:desk` refused) |
| `skip_clear` | `next_at`, `skip_until`, `hot_list`, `session` all `NULL` | `oc.sh optimizer skip --clear` (`program:<P>`, `role:primary`, or attested active `desk-run`; standing `role:desk` refused) |
| `release` | `next_at`, `skip_until`, `hot_list` all `NULL`; non-empty `session` and `why` | `oc.sh optimizer release` (`program:<P>`, `role:primary`, or attested active `desk-run`; standing `role:desk` refused; target `row == ANALYST.wallclock`) |

- **Real-owner chooser, ladder, and background-policy wiring (`[ap:KTMN9J]` rev 3 Stage 2):**
  - `scripts/oc_optimizer.py` reads Neon background admission strictly from the sole owner `background_seat_policy.neon_allowed` (`Classification(row=row_name, launcher="oc_optimizer")` in `cmd_start`; `Classification(row="ANALYST.wallclock", launcher="oc_optimizer.fleet")` in `_once_over_seat`/`cmd_once_over` over `config/allocator-providers.json` `background_work`), conditionally checks sole `engine.neon_gate.require_open(active_room)` before socket capture when `neon_allowed` is `True`, and calls `oc_seat_posture.choose_seat(..., prefer_quick=True)` over `Room.allocator_ladders` (`wallclock_optimizers` for clock/tower/once-over; `side_channel_veto` for `--mode veto`; R14 program-scoped role ladders resolved before global; global ladders are owned solely by `role:primary` per `engine/alloc/store.py:1554` and `opc-allocator.md`).
  - Default ladder launches forward the exact resolved qualified `--ladder` (`SeatChoice.ladder`, e.g. `program:[ap:P]:<local_name>` or `global:*:<name>`, no `--agent`) in `cmd_start` (`seat_command`/`start_seat`) and `agent=None, ladder=seat.get("ladder") or LADDER` in `cmd_once_over` into `oc_seat.sh quick` / `oc_seat.cmd_quick`, which matches exact `ladder_id` in `_select_named_ladder_row`, stamps `sessions.{requested_ladder, requested_rung}`, and walks permitted admission refusals (`neon_gate_closed`, `claude_quota`, `seat_cap`) via `_walk_choose_seat_and_start`; explicit `--agent` overrides remain preserved (with resolved `--ladder` when on-ladder and without `--ladder` when off-ladder).
- **Deleted whole:** legacy 30-minute doorbell sweep, Docket/Switchboard state reads, `rules.clock_passes` projections, `preload_rewrite`, duplicate local unit-registry checks (`J2`), and timer-wait loops.
