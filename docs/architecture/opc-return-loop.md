# The return loop: Mail (`I-5`), `oc.sh ring` (`M1`), `oc.sh step` (`C3`), Desk intake, and `fork_return`

**Beacon tags:** `opc-mail`, `opc-engine`, `opc-basic`.
**Related diagrams:** [fork lane](opc-fork-lane.md) (`opc-fork-lane`), [Desk flow](opc-desk.md) (`opc-desk-delivery`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [program core](opc-program-core.md) (`opc-program-core`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against joined `346e1db56` source (Mail `scripts/engine/msg/{vocab,store,worker}.py`; M1 `scripts/oc_ring.py`, `scripts/oc_inbox_agent.py`; C3 `scripts/oc_step.py`, `scripts/conductor_loads.py`; Desk 8a `scripts/oc_desk.py` & `scripts/engine/desk/{store,fillers}.py`; Dan's settled cuts `[ap:U2PV19]` applied). Consumer-pending for `10d`: `M2`/`M3` (`oc_steer.py` offer-flag retirement, `oc_engine.py`, `job:oc-seat-cutoff`), `O1`/`O5` standing-role clients.

All message passing, worker-return wakes, timers, and Conductor handoffs run through **one** table (`state.messages`), **one** send/loop path (`Mail.send` + `Mail.step` -> `MailWorker.pass_one` / `settle_one`), **one** wake verb (`oc.sh ring`), and **one** page-blind Conductor dispatch step (`oc.sh step`). Switchboard, legacy bookkeeping, and G-U10-12 automatic PAGE/COMMITMENT starts (`[ap:U2PV19]`) are deleted; the `fork_return` lane and Dan's 5-minute Desk intake flow stay.

## 1. End-to-end Mail loop, `M1` rings/inbox, `C3` keyed step dispatch, and 5-minute Desk intake

```mermaid
flowchart TB
    subgraph PROD["Producers · I-3 Attested Callers & Joined M1 / C3 CLIs"]
        RING["scripts/oc_ring.py (M1 · I-10 & F5)<br/>oc.sh ring --on M-<n> (wake='covered:<n>')<br/>oc.sh ring --at <time> (wake='at:<canonical>')<br/>oc.sh checkin [--until T] -> Deadlines.checkin ('state','supervision')"]
        STEP["scripts/oc_step.py + scripts/conductor_loads.py (C3)<br/>oc.sh step [ap:P] --return [ap:R] --jobs-file F [--dry-run] [--json]<br/>page-blind, journal-free keyed dispatch act (never reads return page)<br/>conductor_loads: pure U3 v1 manifest selection & summary_card"]
        INB["scripts/oc_inbox_agent.py (M1 · U4-P8 / U4-P17)<br/>oc.sh inbox_agent status | beat | show | queue | log | relay<br/>relay -> Desk.record_inbox_relay ('desk','state') to role:desk | role:primary"]
        STOP["Worker Stop & Return (Unit 5 oc_card.py)<br/>oc.sh card --done|--partial|--failed|--halted|--waiting|--handoff --covers M1<br/>triggers covered:M1 ring -> waiting Conductor / fork_return lane"]
    end

    subgraph MAIL["Core Mail Engine · scripts/engine/msg/{vocab,store,worker}.py"]
        SEND["Mail.send (I-5 · Store.write('state'))<br/>closed kinds: steer | ask | answer | ring | notice | carry<br/>deliveries: steer | queue · wakes: None | now | at:<T> | covered:<id><br/>runs F6 X14 (5-min scheduled wake), F4 X14 (door/provenance), F6 X18 (custodian)"]
        TBL[("engine.sqlite3 · state.messages<br/>states: waiting | passing | passed | not known | returned<br/>post-COMMIT 0-byte state.wake signal")]
        LOOP["Mail.step (single engine loop · M3 oc_engine.py client pending 10d)<br/>evaluates wakes (now, at:<T>, covered:<id>, gone:<seat>:<holder>)<br/>checks read_halt_lock + F8 X21 while halted -> spawns per-claim unit"]
        WORK["MailWorker (scripts/engine/msg/worker.py)<br/>pass_one (U4-P3): delivers claimed message to Claude/Neon host or OpenCode<br/>settle_one (U4-P4): settles OpenCode delivery via exact inbox match"]
    end

    subgraph CONS["Recipients & Kept Lanes"]
        COND["program:[ap:P] Conductor & Kept fork_return Lane<br/>receives covered:M1 / gone: rings & steers<br/>(G-U10-12 auto PAGE/COMMITMENT starts cut [ap:U2PV19])"]
        DESK["5-Minute Desk Intake (config/seat_roles.toml period_s=300)<br/>role:inbox -> role:desk (dispatcher -> fresh desk-run) -> role:primary<br/>(opc-desk.md)"]
        ROOM["Room (I-4 · read-only)<br/>Room.message · Room.messages · Room.rings · Room.open_state_watch"]
    end

    RING --> SEND
    STEP -->|"keyed U2-P5 starts + rings"| SEND
    INB -->|"Desk.record_inbox_relay"| SEND
    STOP -->|"cover + ring wake"| SEND
    SEND --> TBL --> LOOP --> WORK
    WORK --> COND
    WORK --> DESK
    TBL --> ROOM
```

## 2. Joined removals and `10d` pending clients (`346e1db56`)

- **Deleted on `346e1db56`:** `scripts/engine/switchboard/**`, `scripts/engine/dk/**`, legacy Conductor bookkeeping module, legacy polling relay/seat waits, and G-U10-12 automatic PAGE/COMMITMENT execution (`[ap:U2PV19]`).
- **Settled Dan cuts (`[ap:U2PV19]`):** the steer offer flag is cut (`oc.sh ask` offers stay; `M2`/`C1` deletes it from `oc_steer.py` in `10d`); `fork_return` stays.
- **Pending `10d`:** `M2` (`oc_steer.py` cleanup & retirement of legacy Mail utilities), `M3` (`oc_engine.py`, `job:oc-infra-watch`, `job:oc-seat-cutoff`), `O1`/`O5` standing-role clients.
