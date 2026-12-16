# Boom: `oc-boom.service`, `Boom.claim_run` owner fence, `boom.wake`, and `oc.sh view --wait`

**Beacon tag:** `opc-boom`.
**Related diagrams:** [addressing and identity](opc-addressing.md) (`opc-addressing`), [App View](opc-view.md) (`opc-view`), [Manager App surface](opc-app-surface.md) (`opc-app-surface`), [seat allocator](opc-allocator.md) (`opc-allocator`).
**Status:** Reconciled against joined `346e1db56` source (`scripts/engine/app/pairings.py` `is_dan_door`, `scripts/engine/prog/boom.py`, `scripts/oc_view_sources.py`; `a1a639d9d` Unit 8/9 locked draft). Consumer-pending for `10d`: `O3` Boom client rebuild (`scripts/oc_boom.py` / `Room.await_boom_runs`) and `9h` Manager App button UI.

Boom runs standing-account builds and on-demand research views through `engine.sqlite3` (`prog_boom_*`), supervised by one systemd system timer (`oc-boom.{service,timer}`), fenced by `I-9` `NOT NULL` owner witnesses in working states, and awaited by kept `oc.sh view --wait` over post-COMMIT `boom.wake`. Manager App Boom presses are admitted through joined `engine/app/pairings.py:is_dan_door` (`cloudflare_access:<email>` | `paired:<credential_id>`).

## 1. Enqueue, `oc-boom` supervision, `claim_run` witness, publish recovery, and `view --wait`

```mermaid
flowchart TB
    subgraph CALLERS["Boom Callers (O3 client & 9h App UI pending 10d)"]
        CLI["CLI: oc.sh view / oc.sh boom enqueue<br/>Boom.enqueue_run (scope: program | socket | --programless)"]
        APP["Manager App Boom press<br/>(admitted via engine/app/pairings.py is_dan_door:<br/>cloudflare_access:<email> | paired:<credential_id>)<br/>-> Boom.enqueue_run"]
        WAIT["Kept: oc.sh view ... --wait<br/>oc_view_run.await_boom_runs -> Room.await_boom_runs (O3 pending 10d)<br/>(zero engine.sqlite3/WAL path in caller · zero time.sleep · zero deadline;<br/>exits on TERMINAL_STATES: ready | failed | cancelled)"]
    end

    subgraph SVC["Systemd Supervision · oc-boom.{service,timer} (O3 client pending 10d)"]
        TIMER["oc-boom.timer -> oc-boom.service (job:oc-boom, I-13 acts 1 & 2)<br/>KillMode=control-group · literal deadline (Dan [ap:ERSQ0A]) + ExecStopPost=<br/>runs oc.sh boom step -> Boom.drive_step · prune_runs_step · sweep_idle_blobs · reclaim_step"]
        CHILD["Awaited worker child: oc.sh view_run --run <id><br/>calls Boom.claim_run under its OWN PID I-9 witness (U9L-1)<br/>execute_claimed_run -> publish_claimed_run"]
        PUBREC["--publish-only / recover_publish (U9M-2)<br/>dead-owner publishing -> failed/owner_died keeping publication_state='pending'<br/>so recover_publish repeats and converges"]
    end

    subgraph STORE["engine.sqlite3 (prog.boom) + Room (I-4) + boom.wake"]
        TBL[("prog_boom_* tables<br/>working-states-only CHECK (owner_witness NOT NULL in working states;<br/>terminal null-owner cohorts preserved, U9M-1)<br/>ZERO no_chinese column -> reads Room.program(P).exclusions")]
        WAKE["0-byte <store_dir>/boom.wake<br/>touched STRICTLY AFTER Store.write('prog') commits into TERMINAL_STATES<br/>raises non-swallowed BoomWakeSignalError on OSError (U9K-1)"]
        ROOM["Room.boom · Room.boom_run · Room.boom_runs · Room.boom_answer<br/>Room.program(P).exclusions (propagated to Unit 6 choose_seat)"]
    end

    CLI --> TBL
    APP --> TBL
    TIMER -->|"spawns & awaits child"| CHILD
    CHILD -->|"Boom.claim_run (I-9 own PID witness)"| TBL
    CHILD -. "publish crash recovery" .-> PUBREC --> TBL
    TBL -->|"post-COMMIT terminal transition"| WAKE
    WAKE -->|"wakes"| ROOM
    WAIT -->|"read-only await"| ROOM
    TBL --> ROOM
```

## 2. Locked invariants and retired machinery

- **Child-owned claim witness (`U9L-1`):** `execute_claimed_run` and `publish_claimed_run` run strictly inside the claiming `oc.sh view_run` process (either synchronous CLI or `oc-boom.service`'s awaited child `oc.sh view_run --run <id>`) after `Boom.claim_run` returns `'claimed'` under that process's own `I-9` PID witness.
- **Protected-program exclusions:** Boom carries no `no_chinese` column or flag; every gatherer/answerer/finder seat choice reads `Room.program(P).exclusions` and passes `program` through Unit 6 `choose_seat`.
- **Deleted at `O3` (`10d`):** `engine/prog/boom_migrate.py`, `BoomNotMigrated`, `attach_owner`, `spawn_owner`, `Boom.step`, `Boom._current_boot_id` (replaced by `I-9`), `oc_view_run.wait_runs` polling loop and absent-row-as-`"ready"` coercion, and `Room.boom(..., include_questions=...)`.
