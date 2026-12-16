# Boom: `oc-boom.service`, `prog.boom` v3, `Boom.claim_run` owner fence, `boom.wake`, and `oc.sh view --wait`

**Beacon tag:** `opc-boom`.
**Related diagrams:** [addressing and identity](opc-addressing.md) (`opc-addressing`), [App View](opc-view.md) (`opc-view`), [Manager App surface](opc-app-surface.md) (`opc-app-surface`), [seat allocator](opc-allocator.md) (`opc-allocator`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_boom.py`, `config/boom.json`, `scripts/engine/prog/boom.py` v3, `scripts/systemd/oc-boom.{service,timer}`, `scripts/engine/app/pairings.py` `is_dan_door`, `scripts/oc_view_sources.py`, `transcription-pane/static/{boom,boom-question}.js`; `O3`, `9h`, Desk D-782 21540 s deadline, and Dan Cut 1 `[ap:CDRNX9]` applied).

Boom runs standing-account builds and on-demand research views through `engine.sqlite3` (`prog.boom` v3, floors 3/3, 8 `prog_boom_*` tables), supervised by one `pause`-class systemd system timer (`oc-boom.{service,timer}` with literal `TimeoutStartSec=21540` / `TimeoutStopSec=21540` per Desk D-782 and Dan `[ap:ERSQ0A]`), fenced by `I-9` `NOT NULL` owner witnesses in working states, and awaited by kept `oc.sh view --wait` over post-COMMIT `boom.wake`. Manager App Boom presses (`transcription-pane/static/boom.js`, `boom-question.js`) are admitted strictly through `engine/app/pairings.py:is_dan_door` (`cloudflare_access:<email>` | `paired:<credential_id>`). Cut 1's answer-checking model flag (`[ap:CDRNX9]`) is removed.

## 1. Enqueue, `oc-boom` supervision (`O3`), `claim_run` witness, publish recovery, and `view --wait`

```mermaid
flowchart TB
    subgraph CALLERS["Boom Callers (O3 & 9h Landed)"]
        CLI["CLI: oc.sh view / oc.sh boom step | reclaim<br/>Boom.enqueue_run (scope: program | socket | --programless)<br/>(Cut 1 answer-check flag removed [ap:CDRNX9])"]
        APP["Manager App Boom press (9h: boom.js · boom-question.js)<br/>admitted via engine/app/pairings.py is_dan_door:<br/>cloudflare_access:<email> | paired:<credential_id><br/>-> Boom.enqueue_run"]
        WAIT["Kept: oc.sh view ... --wait<br/>oc_view_run.await_boom_runs -> Room.await_boom_runs<br/>(zero engine.sqlite3/WAL path in caller · zero time.sleep · zero deadline;<br/>exits on TERMINAL_STATES: ready | failed | cancelled)"]
    end

    subgraph SVC["Systemd Supervision · oc-boom.{service,timer} (O3 · Desk D-782)"]
        TIMER["oc-boom.timer -> oc-boom.service (job:oc-boom, pause-class, I-13 acts 1, 2, 7)<br/>ConditionPathExists=!/var/lib/oc-tripwire/halt.lock · KillMode=control-group<br/>TimeoutStartSec=21540 / TimeoutStopSec=21540 (D-782, Dan [ap:ERSQ0A])<br/>ExecStart=oc.sh boom step · ExecStopPost=oc.sh engine stopped<br/>Boom.drive_step (config/boom.json boom_detail_retention_s=86400 +<br/>I-9 waiter/blob retention + inline reclaim_step)"]
        CHILD["Awaited non-detached worker child: oc.sh view_run --run <id><br/>2-form CAS Boom.claim_run under its OWN PID I-9 witness (U9L-1)<br/>execute_claimed_run -> publish_claimed_run"]
        PUBREC["--publish-only / recover_publish (U9M-2)<br/>dead-owner publishing -> failed/owner_died keeping publication_state='pending'<br/>so recover_publish repeats and converges"]
    end

    subgraph STORE["engine.sqlite3 (prog.boom v3 · 8 tables) + Room (I-4) + boom.wake"]
        TBL[("prog_boom_{accounts,aliases,meta,operations,programs,reclaim,runs,waiters}<br/>v3 floors 3/3 · working-states-only owner_witness NOT NULL CHECK<br/>(terminal null-owner cohorts preserved, U9M-1)<br/>ZERO no_chinese column -> reads Room.program(P).exclusions")]
        WAKE["0-byte <store_dir>/boom.wake<br/>touched STRICTLY AFTER Store.write('prog') commits into TERMINAL_STATES<br/>raises non-swallowed BoomWakeSignalError on OSError (U9K-1)"]
        ROOM["Room.boom · Room.boom_run · Room.boom_runs · Room.boom_answer<br/>Room.await_boom_runs · Room.program(P).exclusions (-> choose_seat)"]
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

## 2. Locked invariants and retired machinery (`O3`, `[ap:CDRNX9]`)

- **Child-owned claim witness (`U9L-1`) & synchronous `oc-boom.service` (`O3`):** `oc.sh boom step` runs `Boom(store).drive_step` synchronously (reconciling I-9 dead owners, spawning and awaiting each `oc.sh view_run --run <id>` child with nothing detached, pruning detail rows past `config/boom.json` `boom_detail_retention_s` = `86400`, pruning I-9 waiters/blobs, and running `reclaim_step` inline); `oc.sh boom reclaim` invokes `Boom.reclaim_step` directly.
- **Protected-program exclusions:** Boom carries no `no_chinese` column or flag; every gatherer/answerer/finder seat choice reads `Room.program(P).exclusions` and passes `program` through Unit 6 `choose_seat`.
- **Deleted/retired (`O3`, `[ap:CDRNX9]`):** `engine/prog/boom_migrate.py`, `BoomNotMigrated`, `attach_owner`, `spawn_owner`, `Boom.step`, `Boom._current_boot_id` (replaced by `I-9`), `oc_view_run.wait_runs` polling loop and absent-row-as-`"ready"` coercion, `Room.boom(..., include_questions=...)`, and Cut 1's answer-checking model flag.
