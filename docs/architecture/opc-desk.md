# The Desk: 5-minute intake flow, fresh run sessions, Grill Me, and ruling custody

**Beacon tags:** `opc-desk-delivery`, `opc-memory`, `opc-desk-rulings`.
**Related diagrams:** [Desk rulings store](opc-desk-rulings.md) (`opc-desk-rulings`), [memory stores](opc-memory.md) (`opc-memory`), [return loop](opc-return-loop.md) (`opc-mail`), [addressing and identity](opc-addressing.md) (`opc-addressing`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Design `§9` `[ap:65LCBQ]` (*The Desk flow*), F6 LOCK `[ap:HFMW0X]` (`X18`, `desk_runs`/`desk_run_items`/`desk_relays`), `sw1-b` LOCK `[ap:WM6J6C]` (`X19`, 1 h `job:oc-seat-cutoff`), `chrsw-b` LOCK `[ap:G9N051]` (`CH-S`, `CH-W`, `X21`), Unit 8 LOCK `[ap:22G3A3]`, and Unit 4 LOCK `[ap:H3D8XE]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

All Desk coordination runs through the one store (`engine.sqlite3`), the one read path (`Room`), and Dan's 5-minute `role:inbox -> role:desk -> role:primary` cadence (`period_s = 300` in `config/seat_roles.toml`). `role:desk` is a dispatcher only: every batch runs in a fresh `role=desk-run` session started through U2-P5, bounded by `sw1-b`'s 1-hour cutoff (`job:oc-seat-cutoff`, `X19`) and `O22` deadline rings.

## 1. The 5-minute `role:inbox -> role:desk -> role:primary` Desk flow (`§5.4`, F6, `sw1-b`)

```mermaid
flowchart LR
    S1["bare --manager · current · inbox<br/>program reply · done/partial/waiting notice"] -- "Mail.send (locked X14, step 0 fail-closed)<br/>wake at:<next 5-min boundary>" --> IN["role:inbox<br/>period_s = 300 (seat_roles.toml)"]
    S2["--manager desk"] -- "Mail.send (locked X14, step 0 fail-closed)<br/>wake at:<next 5-min boundary>" --> DK["role:desk (dispatcher only)<br/>period_s = 300 (seat_roles.toml)"]
    S3["--manager primary · halted/failed notice<br/>emergency stop"] -- "Mail.send: wake now" --> PR["role:primary (the Manager)"]

    IN -- "oc.sh inbox relay (desk,state; _is_ring_root)<br/>1 steer (X14 at:T) + desk_relays(inbox_relay, seq=1)" --> DK
    IN -- "oc.sh inbox relay --to primary<br/>1 steer (wake now) + desk_relays(inbox_relay, seq=1)" --> PR
    IN -- "settles standing permission<br/>CH-F6-1 (X18) answer (unrelayed ask)" --> ANS["root.sender (answer:root / revN)"]

    DK -- "oc.sh desk run (U2-P5 Tx1 + locked X8 Tx2)<br/>_is_ring_root filter; desk_runs(open) + desk_run_items(open by root)<br/>+ covered:M1 ring (Tx1 refusal -> desk-retry:admission:T)" --> W["fresh Desk run session W<br/>role=desk-run (all + launchable + capped 50)"]

    W -- "oc.sh desk rule --deliver answer (desk,state)<br/>idempotent commit_ruling + CH-F6-1 (X18) answer/rev<br/>exit=ruled; foreground L5 ingest" --> ANS
    W -- "oc.sh desk ask-proxy (U2-P5, role=desk-grill)<br/>grill:<run>:<round> ask · oc.sh room answer · oc.sh ring --on<br/>Room.answers_for · ruling grill: {used, proxy_session, rounds}" --> GRILL["Grill Me stand-in<br/>agents/memory/proxy.md"]
    W -- "oc.sh desk rule --deliver to-manager<br/>desk:ruling notice + desk_relays(ruling_to_manager)" --> PR
    W -- "oc.sh desk rule --deliver to-program<br/>desk:ruling steer + desk_relays(ruling_to_program)" --> PG["program:[ap:P] Conductor<br/>CH-F6-1 (X18) sole ask owner"]
    PG -- "oc.sh room answer (CH-F6-1 X18)" --> ANS

    W -- "oc.sh desk finish (desk,state)<br/>escalate + desk_relays(escalate) + --for-dan<br/>desk-cards + explain owed" --> PR
    W -- "oc.sh desk explain DR-... --write-report<br/>CAS owed->claimed->started->done<br/>covered:M1 -> role:desk; refusal -> desk-retry:explain:T" --> EX["desk-explain worker<br/>report_ap (never pre_c7_report)"]

    DK -- "covered:M1 passed & state != finished<br/>oc.sh desk run-close (I-8 close W)<br/>exit!=NULL -> done + cards + explain owed<br/>exit=NULL -> released; desk-retry:close:run -> at:T" --> DK
    PR -- "Desk.record_fate overrule (desk,state)<br/>desk_relays(fate_overrule -> role:primary)<br/>enables CH-F6-1 (X18) primary revN answer" --> ANS
    PR -- "oc.sh desk relay (primary_relay / primary_revision)<br/>custody-validated steer (X14 at:T) + desk_relays(seq+1)" --> DK

    SW["packet-sw1-b (LOCKED [ap:WM6J6C])<br/>job:oc-seat-cutoff (5-min) · candidate-only oc.sh engine seat-cutoff<br/>CH-CUT (X19) · Dan [ap:MGS0KW] 1 h cutoff"] -. "1 h after started_at: close_requested_by=job:oc-seat-cutoff<br/>fires covered:M1 (rang_on=closed) + notice seat-cutoff:W -> role:primary" .-> W
```

## 2. Standing roles, check-in, and retired machinery

- **Standing-seat lifecycle (`oc_standing.py`, Unit 8):** `oc.sh standing holder [role]`, `hand-over <role>` (I-6, renews holder deadline), `recover` (`oc-standing-recover.{service,timer}`, case 5), `stop <role>` (N-1 stand-down fact), `wait-on "[ap:P]" [--clear]` (N-2, cleared on seal/done-stop via `CH-W` `X7`/`X5`), and `oc-check-in.timer` (50 min, `oc.sh standing check-in` keyed `check-in:<INVOCATION_ID>` to `role:inbox`).
- **Delete-guard decisions (`G5`):** `role:desk` issues approved delete decisions through `oc.sh backup decide --action delete --apply` (never via legacy reviewer subprocesses).
- **Read-only explanation default:** `oc.sh desk explain DR-... [--json]` is strictly read-only by default (`--again` alone starts nothing); `--write-report` is the explicit writer opt-in.
- **Deleted whole:** legacy Desk sweep service/timer and `engine/desk/sweep.py`, Docket (`engine/dk/**`), `seats_batches` and `seats_items`, `desk_deliveries`, legacy Desk proxy tables, and `desk-wake-*` units.
