# Wall-clock optimizer: `job:oc-optimizer` act-5 sessions, `optimizer_passes`, `J2` X-12 installer, and `Room` reads

**Beacon tags:** `opc-optimizer-clock`, `opc-basic`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [seat allocator](opc-allocator.md) (`opc-allocator`), [program core](opc-program-core.md) (`opc-program-core`), [return loop](opc-return-loop.md) (`opc-return-loop`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/optimizer/{schema,store}.py`, `scripts/oc_optimizer.py`, `scripts/systemd/oc-optimizer.{service,timer}`, `scripts/engine/room.py`, `config/field_ownership.toml`; `9c` and `J2` X-12 `check_timer_registry_for_enable` installer gate applied).

The wall-clock optimizer runs strictly on first-class `engine.sqlite3` facts through `Room` and its single declaration table (`optimizer_passes`). Its scheduled systemd unit (`oc-optimizer.{service,timer}`, attested as `job:oc-optimizer`, installed strictly through O9's X-12 `oc_tripwire.check_timer_registry_for_enable` gate in `J2`) launches bounded optimizer sessions via `U2-P5` (act 5), which read `Room` and conclude explicitly with `oc.sh optimizer done` and `oc.sh card --... --covers M1 --close`. Every legacy doorbell sweep, Docket query, Switchboard projection, and timer-wait edge is deleted.

## 1. Scheduled `job:oc-optimizer` (`J2` X-12 gated), `optimizer_passes` declarations, and `Room` reads

```mermaid
flowchart TB
    subgraph SCHED["Scheduled System Unit · scripts/systemd/oc-optimizer.{service,timer} (J2 · Dan [ap:ERSQ0A])"]
        TMR["oc-optimizer.{service,timer} (pause-class)<br/>job:oc-optimizer · I-13 acts: own_failure, notice, scheduled_start, close<br/>oc_optimizer.py install gated via X-12 oc_tripwire.check_timer_registry_for_enable (J2)<br/>literal systemd deadline + ExecStopPost="]
    end

    subgraph CLI["Wall-Clock Optimizer CLI · scripts/oc_optimizer.py"]
        OPS["Lifecycle & Inspection Verbs<br/>once-over (reads Room & starts due clock passes)<br/>start [--mode clock|tower|veto] · resume [--mode tower|veto]<br/>done (--hot-list, --next | --why-file) · skip (--until | --clear)<br/>release (--session, --why-file) · status · digest · install (X-12)"]
    end

    subgraph STORE["engine.sqlite3 · optimizer module (v1) + Room (I-4)"]
        WR["engine/optimizer/store.py · record_pass_event<br/>sole writer inside Store.write('optimizer')"]
        TBL[("optimizer_passes (10 cols · 2 optimizer_passes_* indexes)<br/>id · program · kind (done | skip | skip_clear | release)<br/>session · hot_list · next_at · skip_until · why · at · by<br/>(zero scheduling copies · zero defaults · zero FKs)")]
        ROOM["Room (I-4, engine.sqlite3)<br/>Room.optimizer_passes · Room.optimizer_program_summary<br/>Room.programs · Room.open_sessions · Room.sessions_overlapping<br/>Room.allocator · Room.seat · Room.session"]
    end

    subgraph SESSION["Bounded Optimizer Session (U2-P5 Act 5)"]
        PASS["Clock / Tower / Veto Pass Session<br/>reads Room & program hot list<br/>records declaration via oc.sh optimizer done<br/>ends with oc.sh card --done --covers M1 --close"]
    end

    TMR -->|"oc.sh optimizer once-over"| OPS
    OPS -->|"read-only projection & digest"| ROOM
    OPS -->|"U2-P5 scheduled_start"| PASS
    OPS -->|"done | skip | skip_clear | release"| WR --> TBL --> ROOM
    PASS -->|"oc.sh optimizer done"| WR
    PASS -->|"oc.sh card --close"| ROOM
```

## 2. Declaration kinds (`scripts/engine/optimizer/schema.py`) and removed paths (`2a578068a`)

| `optimizer_passes.kind` | Allowed payload constraints (enforced by SQLite `CHECK`) | Caller |
|---|---|---|
| `done` | `skip_until IS NULL` and (`next_at IS NOT NULL` or non-empty `why`); optional `session`, `hot_list` | `oc.sh optimizer done` |
| `skip` | `next_at`, `hot_list`, `session` all `NULL`; non-empty `why`; optional `skip_until` | `oc.sh optimizer skip` |
| `skip_clear` | `next_at`, `skip_until`, `hot_list`, `session` all `NULL` | `oc.sh optimizer skip --clear` |
| `release` | `next_at`, `skip_until`, `hot_list` all `NULL`; non-empty `session` and `why` | `oc.sh optimizer release` |

- **Deleted whole:** legacy 30-minute doorbell sweep, Docket/Switchboard state reads, `rules.clock_passes` projections, `preload_rewrite`, duplicate local unit-registry checks (`J2`), and timer-wait loops.
