# The Desk: 5-minute intake flow, fresh run sessions, Grill Me, `oc-seat-cutoff`, and standing seats

**Beacon tags:** `opc-desk-delivery`, `opc-memory`, `opc-desk-rulings`.
**Related diagrams:** [Desk rulings store](opc-desk-rulings.md) (`opc-desk-rulings`), [memory stores](opc-memory.md) (`opc-memory`), [return loop](opc-return-loop.md) (`opc-mail`), [addressing and identity](opc-addressing.md) (`opc-addressing`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/desk/{schema,store,fillers}.py` v4, `scripts/oc_desk.py`, `scripts/oc_standing.py`, `scripts/oc_engine.py`, `scripts/systemd/oc-{seat-cutoff,standing-recover,check-in}.{service,timer}`, `config/seat_roles.toml`, `config/standing_roles.toml`; `M3` `job:oc-seat-cutoff`, `O1` `oc_standing.py`, `[ap:95BZJ7]`, and `[ap:U2PV19]` applied).

All Desk coordination runs through the one store (`engine.sqlite3`), the one read path (`Room`), and Dan's 5-minute `role:inbox -> role:desk -> role:primary` cadence (`[scheduled_seats]` in `config/seat_roles.toml`, `period_s = 300`). `role:desk` is a dispatcher only: every batch runs in a fresh `role=desk-run` session started through `U2-P5` + `X8`, bounded by `O22` deadline rings and landed `M3` `oc-seat-cutoff.{service,timer}` (Dan's 1-hour cutoff `[ap:MGS0KW]`). Answer revisions travel as ordinary messages with `supersedes`; removed retry rings, multi-hop revision chains, and stateful explanation lifecycles (`[ap:95BZJ7]`) do not exist.

## 1. The 5-minute `role:inbox -> role:desk -> role:primary` Desk flow (`§5.4`, F6 v4, `M3`, `O1`)

```mermaid
flowchart LR
    S1["bare --manager · current · inbox<br/>program reply · done/partial/waiting notice"] -- "Mail.send (X14 x14_scheduled_wake, Step 0 fail-closed)<br/>wake at:<next 5-min boundary>" --> IN["role:inbox<br/>period_s = 300 (seat_roles.toml)"]
    S2["--manager desk"] -- "Mail.send (X14 x14_scheduled_wake)<br/>wake at:<next 5-min boundary>" --> DK["role:desk (dispatcher only)<br/>period_s = 300 (seat_roles.toml)"]
    S3["--manager primary · halted/failed notice<br/>emergency stop"] -- "Mail.send: wake now" --> PR["role:primary (the Manager)"]

    IN -- "Desk.record_inbox_relay (desk,state; _is_ring_root)<br/>delivery='queue' steer (X14 at:T) + desk_relays(inbox_relay, seq=1)" --> DK
    IN -- "Desk.record_inbox_relay --to primary<br/>steer + desk_relays(inbox_relay, seq=1)" --> PR
    IN -- "settles standing permission<br/>X18 x18_answer_custodian (unrelayed ask)" --> ANS["root.sender (answer)"]

    DK -- "oc.sh desk run (U2-P5 Tx1 + X8 x8_start_run in (desk,state) Tx2)<br/>_is_ring_root filter; desk_runs(open) + desk_run_items(open by root)<br/>+ covered:M1 ring" --> W["fresh Desk run session W<br/>role=desk-run"]

    W -- "oc.sh desk rule --deliver answer (desk,state)<br/>idempotent Desk.commit_ruling + X18 4-case custodian check<br/>exit=ruled; foreground Level-5 ingest" --> ANS
    W -- "oc.sh desk ask-proxy (U2-P5, role=desk-grill)<br/>grill:<run>:<round> ask · oc.sh room answer · oc.sh ring --on<br/>Room.answers_for · ruling grill_json" --> GRILL["Grill Me stand-in<br/>agents/memory/proxy.md"]
    W -- "oc.sh desk rule --deliver to-manager<br/>desk:ruling notice + desk_relays(ruling_to_manager)" --> PR
    W -- "oc.sh desk rule --deliver to-program<br/>desk:ruling steer + desk_relays(ruling_to_program)" --> PG["program:[ap:P] Conductor<br/>X18 sole ask custodian"]
    PG -- "oc.sh room answer (X18 custodian check)" --> ANS

    W -- "oc.sh desk finish -> Desk.finish_run (desk,state)<br/>escalates unruled items via desk_relays(escalate) + for_dan_json<br/>+ desk-cards:<run_id> notice to role:primary" --> PR
    DK -- "oc.sh desk explain --write-report | --start | --owed<br/>reads Room.desk_explanations_active (report_ap IS NULL)<br/>Desk.record_report_ap -> U2-P5 role=desk-explain" --> EX["desk-explain worker<br/>report_ap (never pre_c7_report)"]

    DK -- "covered:M1 passed & state == open<br/>oc.sh desk run-close -> Desk.close_run (desk,state)<br/>state=superseded · exit!=NULL -> done + surviving desk-cards<br/>exit=NULL -> released · I-8 close W" --> DK
    PR -- "oc.sh desk fate -> Desk.record_fate (desk,state)<br/>close | confirm | overrule | wipe<br/>overrule/wipe sends superseding notice desk:fate:<id>:<rev>" --> PR
    PR -- "oc.sh desk relay -> Desk.relay_from_primary (desk,state)<br/>primary_relay | primary_revision steer (X14 at:T) + desk_relays(seq+1)" --> DK

    SW["oc-seat-cutoff.{service,timer} (M3 landed · pause-class)<br/>job:oc-seat-cutoff -> oc_engine.seat_cutoff<br/>X19 · Dan [ap:MGS0KW] 1 h cutoff"] -- "1 h after started_at: close_requested_by=job:oc-seat-cutoff<br/>fires covered:M1 + notice seat-cutoff:W -> role:primary" --> W
```

## 2. Kept Desk features, standing-seat verbs (`O1`), read-only explain default, and retired machinery

- **Standing-seat lifecycle (`O1` landed in `scripts/oc_standing.py`, 6 kept verbs):** `oc.sh standing holder`, `hand-over`, `recover` (`oc-standing-recover.{service,timer}`), `stop` (`operations.standing_stand_downs`), `wait-on` (`operations.program_waits`, cleared on seal and non-sealing lead `--done` via `F8` `X7`/`X5`), and `oc.sh standing check-in` (`oc-check-in.{service,timer}`, 50-min timer sending `check-in:<INVOCATION_ID>` notice to `role:inbox`).
- **Delete-guard decisions (`G5`):** `role:desk` issues approved delete decisions through `oc.sh backup decide` (`scripts/backup/decisions.py`).
- **Read-only explanation default (`scripts/oc_desk.py:cmd_explain`):** `oc.sh desk explain DR-... [--json]` prints stored rulings from `Room.desk_history` without mutating state. Passing `--write-report`, `--start`, or `--owed` captures `report_ap` via `Desk.record_report_ap` when `NULL` and dispatches a `role=desk-explain` worker via `oc_seat.dispatch_two_tx` (`m1_key = desk-explain:<rid>` or `desk-explain:<rid>:again:<ts>`).
- **Desk wake (`oc.sh desk wake`):** schedules one `kind='ring'`, `wake='at:<epoch>'` message through `Mail.send` under the caller's attested `I-3` identity.
- **Removed/retired:** legacy Desk sweep service/timer, Docket, legacy batch/item and delivery tables, legacy Desk proxy tables, wake wrapper units, retry rings, stateful explanation claim/takeover machinery, and multi-hop answer-revision chains (`[ap:95BZJ7]`).
