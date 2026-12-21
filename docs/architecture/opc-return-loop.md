# The return loop: Mail (`I-5`), `oc.sh steer`/`ask`/`ring`, `oc.sh engine` (`M2`/`M3`), standing (`O1`), Desk intake, and `fork_return`

**Beacon tags:** `opc-mail`, `opc-engine`, `opc-basic`.
**Related diagrams:** [fork lane](opc-fork-lane.md) (`opc-fork-lane`), [Desk flow](opc-desk.md) (`opc-desk-delivery`), [addressing and identity](opc-addressing.md) (`opc-addressing`), [program core](opc-program-core.md) (`opc-program-core`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Updated against `d2/followup-mail-range-2b` (completing Range 2B of `[ap:TDTYRZ]` rev 4 over `007042a4c` in `scripts/engine/msg/store.py` beside published Range 2A `2c146eac8` in `scripts/engine/msg/worker.py`, `scripts/engine/room.py`, `scripts/oc_steer.py`, `scripts/oc_ask.py`, `scripts/oc_room.py`, `scripts/oc_engage.py`), preserving `M2`/`M3`/`O1`/`O5`, Wave 30 Unit 4 Chain 1 cuts, `[ap:SDBV8V]` `38d5b2e59` next-pause delivery, and the run-on safeguard.
**Dead-claim baseline:** §2 describes the existing implementation on unpublished `d2/followup-close-integration` at `01c60d583`, not an additional delivery mechanism or proof of publication.

All message passing, worker-return wakes, timers, standing-seat check-ins, and Conductor handoffs run through **one** table (`state.messages`), **one** send/loop path (`Mail.send` + `Mail.step`, with `MailWorker.pass_one` / `settle_one` units and in-loop dead-claim settlement), **one** wake verb (`oc.sh ring`), and **one** page-blind Conductor dispatch step (`oc.sh step`). Switchboard, legacy bookkeeping, G-U10-12 automatic PAGE/COMMITMENT starts (`[ap:U2PV19]`), and Dan's Cuts 1/2/3/5/7 (`[ap:CDRNX9]`) are removed; the `fork_return` lane, Dan's 5-minute Desk intake flow, and the rebuilt run-on safeguard (`plugins/runon-safeguard.ts`, `runon_detector.py`, `oc_runon_alert.py`, `config/runon-vocabulary.json`) stay intact.

## 1. End-to-end Mail loop, `M1`–`M3` clients, `O1` standing, `O5` relay, and 5-minute Desk intake

```mermaid
flowchart TB
    subgraph PROD["Producers · I-3 Attested Callers & Landed M1 / M2 / C3 / O1 / O5 CLIs"]
        STEER["scripts/oc_steer.py (M2 · Range 2A)<br/>--manager | --sid | --socket | --queue | --record | --about | --key<br/>Room.recipient_disposition + advisory program G7 · --wait/--max/--deliver-wait<br/>manager_admission (X-8) · ZERO duplicate visibility helper or fallback-program"]
        ASK["scripts/oc_ask.py (Range 2A)<br/>Mail.send(kind='ask') · steer default, explicit --queue<br/>Room.recipient_disposition + advisory program G7 · --wait/--wait-on -> Room.active_answer_for<br/>oc.sh room answer M-<n> --file F (with Room.recipient_disposition)"]
        RING["scripts/oc_ring.py (M1 · I-10 & F5)<br/>oc.sh ring --on M-<n> (wake='covered:<n>') · --at <time> (wake='at:<canonical>')<br/>oc.sh checkin [--until T] -> Deadlines.checkin ('state','supervision')"]
        STEP["scripts/oc_step.py + conductor_loads.py (C3) · scripts/oc_relay.py (O5)<br/>oc.sh step [ap:P] --return [ap:R] --jobs-file F (page-blind keyed dispatch)<br/>oc.sh relay start | step | wait (ring-and-exit) | status | cancel"]
        INB["scripts/oc_inbox_agent.py (M1) · scripts/oc_standing.py (O1)<br/>inbox_agent: status | beat | show | queue | log | relay (Desk.record_inbox_relay)<br/>standing (6 kept verbs): holder | hand-over | recover | stop | wait-on | check-in"]
        RUNON["Kept Run-On Safeguard (NOT cut [ap:CDRNX9] · O21)<br/>plugins/runon-safeguard.ts + runon_detector.py + config/runon-vocabulary.json<br/>-> scripts/oc_runon_alert.py (M2: validate repair_status, admit declared writers, notify)"]
        STOP["Worker Stop & Return (Unit 5 oc_card.py)<br/>oc.sh card --done|--partial|--failed|--halted|--waiting|--handoff --covers M1<br/>triggers covered:M1 ring -> waiting Conductor / fork_return lane"]
    end

    subgraph MAIL["Core Mail Engine · engine/msg/{vocab,store,worker}.py + oc_engine.py (M3)"]
        SEND["Mail.send (I-5 · Store.write('state'))<br/>closed kinds: steer | ask | answer | ring | notice | carry<br/>deliveries: steer | queue · wakes: None | now | at:<T> | covered:<id><br/>runs F6 X14 (5-min scheduled wake), F4 X14 (door/provenance), F6 X18 (custodian)"]
        TBL[("engine.sqlite3 · state.messages (state v10)<br/>states: waiting | passing | passed | not known | returned<br/>idx_messages_to_wake_id · post-COMMIT 0-byte state.wake")]
        LOOP["scripts/oc_engine.py (M3 · oc-engine.service · Type=notify WatchdogSec=3600 [ap:GFLHZS] · Range 2B)<br/>run | pass | pass-one | settle-one | stop-pass | stopped | alert | status | capture | daily<br/>Step 2: session-closed: returns &amp; snapshot-prechecked program-blocked: notices via resolve_sender_notice_target + inspect_recipient<br/>checks read_halt_lock + F8 X21 while halted -> spawns per-claim unit"]
        DUTIES["M3 Scheduled Units & Windows Duties (engine/windows_duties.py + config/windows_watch.toml)<br/>oc-seat-cutoff (pause, X19 1 h [ap:MGS0KW]) · oc-infra-watch (run, [[units]] registry)<br/>oc-access-heal (run, Tailscale fail-closed empty_serve_status_output) ·<br/>oc-workflowy-tab (run) · oc-windows-watch (run) · oc-standing-recover & oc-check-in (O1)"]
        WORK["MailWorker (scripts/engine/msg/worker.py · Range 2A)<br/>inspect_recipient + format_delivery_disposition (single delivery-aware owner)<br/>compose_delivered_text: appends stored reply_to on kind='answer' &amp; carried answers<br/>pass_one (U4-P3) · settle_one (U4-P4)"]
    end

    subgraph CONS["Recipients & Kept Lanes"]
        COND["program:[ap:P] Conductor & Kept fork_return Lane<br/>receives covered:M1 / gone: rings & steers<br/>(G-U10-12 auto PAGE/COMMITMENT starts cut [ap:U2PV19])"]
        DESK["5-Minute Desk Intake (config/seat_roles.toml period_s=300)<br/>role:inbox -> role:desk (dispatcher -> fresh desk-run) -> role:primary<br/>(opc-desk.md)"]
        ROOM["Room (I-4 · 132 public methods · Range 2A)<br/>Room.recipient_disposition · Room.ask_obligation (Priority 1-7) · _resolve_answer_chain<br/>Room.message · Room.messages · Room.active_answer_for · Room.answers_for · Room.rings · open_state_watch<br/>oc.sh room mail obligation M-<n> · mail asks --unanswered · _format_mail_row stored reply_to"]
    end

    STEER --> SEND
    ASK --> SEND
    RING --> SEND
    STEP --> SEND
    INB --> SEND
    RUNON --> SEND
    STOP --> SEND
    DUTIES --> SEND
    SEND --> TBL --> LOOP
    LOOP -->|"claim or OpenCode settle unit"| WORK
    LOOP -->|"in-loop dead-claim outcome (§2)"| TBL
    WORK --> COND
    WORK --> DESK
    TBL --> ROOM
```

`oc.sh steer --record`, a recorded `oc.sh ask` and `inbox_agent log --publish` take the captured page's handle only from the acknowledged reply's `detail.ap_id` through `oc_common.captured_ap`; `messages.record` is that handle, steer freezes only that page, and a reply without `success: true` and `detail.ap_id` refuses before `Mail.send`.

## 2. Existing dead-claim outcomes and sequence ownership

`Mail.step` Step 1 reads `passing` rows and the target's recorded engine, then checks the **claim process** through `I-9`; this is not a recipient-turn verdict. In-loop outcomes revalidate the claim witness, state and mark in independent `Store.write('state')` transactions. A lost CAS changes nothing.

```mermaid
flowchart TB
    SCAN["Mail.step Step 1: passing rows"] --> PROC{"I-9 claim process"}
    PROC -->|"alive or not known"| KEEP["Leave passing unchanged"]
    PROC -->|"gone"| MARK{"marked_at is set?"}
    MARK -->|"no"| UNMARK["In-loop _settle_unmarked<br/>clear claim, target, generation, native_id, rang_on and mark"]
    UNMARK -->|"target program sealed"| RETURNED["returned / sealed"]
    UNMARK -->|"otherwise"| WAIT["waiting"]
    MARK -->|"yes"| ENGINE{"Recorded target engine"}
    ENGINE -->|"Claude"| UNKNOWN["not known + keyed engine notice to role:primary"]
    ENGINE -->|"Neon / antigravity"| NEON{"In-loop _settle_neon<br/>replied_at IS NOT NULL?"}
    NEON -->|"no"| UNKNOWN
    NEON -->|"yes, including an error reply"| PASSED["Witness CAS: passed<br/>passed_at = writer timestamp<br/>passed_seq = max for passed_to + 1"]
    ENGINE -->|"OpenCode; halt lock absent"| UNIT["oc-settle unit -> MailWorker.settle_one<br/>recheck dead marked claim; read native inbox"]
    ENGINE -->|"OpenCode; halted or lock unreadable"| KEEP
    ENGINE -->|"missing or other engine"| KEEP
    UNIT --> EXACT{"Exact native_id match?"}
    EXACT -->|"yes"| PASSED
    EXACT -->|"no"| UNKNOWN
    PASSED --> CARRY["Same transaction: _maybe_carry_on_holder_change<br/>seat address with a different current holder -> messages.carry"]
    CARRY --> ROWS["Original stays passed to original session<br/>idempotent carry uses same seat address and root carry_of"]
```

There are **three existing `passed` outcome implementations**, not just the pass process and the OpenCode settler:

| Writer | Evidence for `passed` | Atomic effects |
|---|---|---|
| `engine.msg.worker.pass_one` | Adapter outcome `written` | Witness CAS to `passed`, outcome-time `passed_at`, next `passed_seq`, holder-change carry |
| `engine.msg.worker.settle_one` | Dead marked OpenCode claim and exact native inbox ID | Witness CAS to `passed`, settlement-time `passed_at`, next `passed_seq`, holder-change carry |
| `Mail.step._settle_neon` in `engine/msg/store.py` | Dead marked Neon claim with recorded `replied_at` | Witness CAS to `passed`, loop-time `passed_at`, next `passed_seq`, holder-change carry |

All three call `_next_passed_seq` (`COALESCE(MAX(passed_seq), 0) + 1` for the original `passed_to`) and `_maybe_carry_on_holder_change` inside the outcome transaction. The latter does nothing for a concrete session address, an absent holder or the same holder; `messages.carry` skips superseded roots and retains sealed-program return semantics. It does not move the original delivery or its sequence to the successor.

A recorded Neon reply may be successful or erroneous: this settlement checks `replied_at`, not `reply_error`. `passed` and a native reply are neither input coverage nor a semantic answer. The single-passing-row index serializes claims per resolved session; it does not collapse these three outcome routes, establish FIFO order or provide batch settlement. OpenCode settlement alone calls the native inbox; `Mail.step` itself makes no engine/host calls.

## 3. Removals, kept features, and remaining final check (`2a578068a`)

- **Deleted whole (`M2`/`M3`/`O1`, `[ap:U2PV19]`, `[ap:CDRNX9]`):** `scripts/engine/switchboard/**`, `scripts/engine/dk/**`, `scripts/oc_doorbell.py`, `scripts/oc_doorbells.py`, `scripts/oc_landing.py`, `scripts/oc_socket_wait.py`, `scripts/oc_stamp.py`, `scripts/oc_timer.py`, `scripts/stallwatch/*`, retired legacy delivery/type/stamp config files, G-U10-12 automatic PAGE/COMMITMENT execution, steer offer flag (`[ap:U2PV19]`), and Dan Cuts 1/2/3/5/7 (`[ap:CDRNX9]`: ask check flags, steer fallback-program/note flags, D4-24 core-closed Manager continuation, and `O12` handoff-line timer).
- **Kept intact:** `fork_return` lane, correlated `oc.sh ask` answers/offers/`--wait`/`--wait-on`, `oc.sh steer --asks`/explicit `--queue`/`--about`/`--wait`/`--deliver-wait`/speaker labels, `NNN-x` & `🔚` page reopening, `oc.sh standing` 6 kept verbs, and the rebuilt **run-on safeguard** (`plugins/runon-safeguard.ts`, `runon_detector.py`, `oc_runon_alert.py`, `config/runon-vocabulary.json`).
- **Pending final changed-dependency check:** any post-Wave-30 Unit 4 Chain 1 updates to `engine/msg/*`, `keeper.py`, `oc_engine.py`, `oc_ask.py`, `oc_steer.py`, or `oc_ring.py` (including removing the one residual comment/token at `oc_steer.py:581`).
