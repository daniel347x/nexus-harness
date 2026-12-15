# The Desk: its start from the engine, its ruling, fate and finish paths

**Beacon tags:** `opc-desk-delivery` (the engine's side: the inbox batch, its offer to the Desk, the keeper's pass),
`opc-memory` (the Desk's commands in `scripts/oc_desk.py`, `scripts/memory/desk_records.py`, `scripts/memory/seats.py`,
`scripts/memory/manager_turns.py`), `opc-desk-rulings` ([ruling store & read paths](opc-desk-rulings.md)), with
`opc-engine` for the keeper and its store, and `opc-mail` for the mailbox every ruling is committed to (the Desk itself
takes no `writer.lock` since the D-4 cutover; the exporter's own turn on it: [opc-export](opc-export.md)). The memory's
stores: [opc-memory](opc-memory.md).
**Committed source identity (Production Before vs. Staging — read before citing):**
- **Production Before (the running architecture drawn in the four diagrams below):** `origin/main` at
  `2e344e4ea961fde37764cc54e2d5cafd426c46a8` (tree `c6eb9bb15657e89505a3ffd689638ef7a72792d5`), verified directly from
  `git show 2e344e4ea:<path>` (post-D-4 Desk cutover, post-W2-C Mail cutover with `desk_deliveries` in `RETIRED_TABLES`,
  W3-A Docket wiring, P4 typed Grill Me proxy tables, M1 read-only index open, and `config/claude-crunch.json` absent).
- **Staging build (deliberately deleted or inactive paths on `d2/part2` / `origin/d2/int-w3` at
  `6faeb5fc4c69891d85d6eaa115f0852c9766d44d`, tree `00f586742e12c329da53db7191d108b72cd18013`):** the staging line is a
  partly migrated build and **does NOT run the inbox-batch or `engine.seats.batch` Desk-offer flow drawn below**.
  Section 0 lists every deleted module and intentionally unported import on `d2/part2` so no specification or audit mixes
  the running production Before (`2e344e4ea`) with the inactive staging build (`6faeb5fc4`).
This document draws the architecture as it is on `origin/main` (`2e344e4ea`), faults included, plus the exact staging
boundary on `d2/part2` (`6faeb5fc4`); it draws no unimplemented After.
**Scope:** how a batch of inbox items reaches a Desk seat (the engine's Desk start), what the Desk's commands write
and read (`desk rule`, `desk close` and the other fates, `desk finish`, `desk cards --open`, `desk settled`,
`desk history`, `desk wake`, `desk explain`, `desk ask-proxy`, `desk conversation`), where their writes queue, and the
engine's retention, which runs in the same keeper pass. How the Desk rules: `docs/memory.md`, *The Desk acts as the
Manager*.

## 0. Staging boundary on `d2/part2` (`origin/d2/int-w3` at `6faeb5fc4`): deliberately deleted and inactive paths

On the Destination 2 staging line (`b39b91edf` and after, verified at `6faeb5fc4`), earlier units deliberately deleted
legacy engine modules and rebuilt `Mail`, `oc_steer`, `ProgRecords`, `Store`, and `Room` ahead of the Desk/F6 unit.
**Nothing in the `engine.seats.batch` or legacy inbox-delivery pipeline runs on `6faeb5fc4`.**

```mermaid
flowchart TB
    subgraph PROD["Production Before · origin/main 2e344e4ea (running; drawn in §§1-5 below)"]
        direction LR
        P_STEER["oc_steer.run_inbox + oc_inbox_agent<br/>engine.seats.{queue,policy,batch,offer_wrapper}"]
        P_KEEP["engine.keeper.Keeper + engine.meta.*<br/>switchboard/watches.py"]
        P_DESK["oc_desk.py + engine.desk.{store,sweep}<br/>legacy engine.msg.Mail + engine.dk.Docket"]
        P_STEER --> P_KEEP --> P_DESK
    end
    subgraph STAGE["Staging line · d2/part2 6faeb5fc4 (partial migration; NOT running Desk delivery)"]
        direction TB
        S_DEL["DELETED by Unit 8 8c (b39b91edf) &amp; Unit 4/5:<br/>scripts/engine/seats/* except __init__.py &amp; forks.py<br/>(batch.py, policy.py, queue.py, offer_wrapper.py, watch.py, health.py, ...)<br/>scripts/engine/meta/* (all 19 files incl. rules.py, index.py, vocab.py, opencode.py)<br/>oc_steer.run_inbox · ProgRecords.{seal,record_stop,scheduled_wait} · Room.{desk_cards,mail_health}"]
        S_REBUILT["REBUILT / KEPT on 6faeb5fc4:<br/>engine.store (desk:3 kept; seats.queue/msg/dk/meta.*/sb.* retired;<br/>module 'seats' restricted to seats_fork_reports &amp; seats_fork_programs)<br/>engine.msg.Mail + oc_steer.py (rebuilt on core state.messages)<br/>Room.rulings (direct RO desk_rulings + 4 child tables, delivery=None)<br/>engine.desk.schema (desk:3) + pure ruling_to_dict"]
        S_INACT["DELIBERATELY INACTIVE / UNPORTED (left for owning F6 / U8-P8 units):<br/>oc_desk.py (:42 from engine.seats import Seats; :335/:346/:819 legacy Mail/Seats;<br/>:470/:503/:510 from engine.seats import batch; :1737 engine.meta.opencode)<br/>engine/desk/store.py (:216 seats.watch; :482 Seats; :766 seats.batch.confirm_offer)<br/>engine/desk/sweep.py (:50-62 seats_batches; :87 engine.meta.index)<br/>engine/keeper.py · oc_inbox_agent.py · switchboard/watches.py<br/>program_cards.{stop,scheduled_wait,typed_wait} · oc_card.wait · oc_engine.desk_health_reading · memory/seats.start_seat"]
    end
    PROD -.-|"separated by committed source identity;<br/>never conflate as one baseline"| STAGE
```

| Seam path | Production Before (`origin/main` `2e344e4ea`) | Staging (`d2/part2` `6faeb5fc4`) | Owning change / disposition |
|---|---|---|---|
| `scripts/engine/seats/batch.py`, `policy.py`, `queue.py`, `offer_wrapper.py`, `watch.py`, `health.py`, `address.py`, `tenures.py`, `duties.py`, `handover.py`, `recover.py`, `roles.py`, `clock.py`, `mirror.py`, `migrate.py`, `forks_migrate.py`, `tenures_backfill.py` | Present and running (inbox queue, delivery table, Desk offers, `confirm_offer`) | **Deleted** (`scripts/engine/seats/` holds only `__init__.py` and `forks.py`) | Deleted by Unit 8 8c (`fb807528b`, merged `b39b91edf`) |
| `scripts/engine/meta/*` (all 19 files: `rules.py`, `index.py`, `holds.py`, `opencode.py`, `records.py`, `vocab.py`, …) | Present and running (`open_waits`, `milestone_verdict`, `rebuild_reading`, `index.session`, `opencode.outcome`, `vocab.get_kind`) | **Deleted** | Deleted by Unit 8 8c (`fb807528b`, merged `b39b91edf`) |
| `scripts/oc_steer.py` (`run_inbox`) & `scripts/engine/msg/store.py` (`Mail`) | `run_inbox` enqueues into `seats+msg`; `Mail(store, Seats(store), desk_mirror=mirror_mail)` over `msg_messages` | **Rebuilt** (`run_inbox` deleted; `oc_steer` sends directly via rebuilt `Mail(store, *, clock=...)` on core `state.messages`, no `ensure`/`Seats`/`desk_mirror`/`require_live`) | Unit 4 4a (`9596efd87`, merged `4c62de795`) |
| `scripts/engine/store.py` (`SCHEMA_CODE_VERSIONS`, `_EXACT_MODULE_TABLES`, `ENGINE_SCHEMA` step 10) | Admits `seats_*`, `meta_*`, `sb_*`, `msg_*`, `dk_*`, `engine_once`/`engine_heartbeat`/`engine_events` | `desk:3` **kept**; `seats.queue`/`seats.tenures`/`seats.waits`/`meta.*`/`sb.*`/`msg`/`strand`/`dk`/`prog.bookkeeping`/`prog.rows` marked `retired`; `seats` writes restricted to `{seats_fork_reports, seats_fork_programs}`; step 10 drops cut `engine_*` tables | Unit 2 (`b8eda16c1`, `1c9d6cf80`) |
| `scripts/engine/prog/store.py` (`ProgRecords`) | Owns `seal` (`prog+seats+msg+dk+desk`), `record_stop`, `upsert_decision_wait`, `schedule_wait` | Narrowed to 7 `EXTENDED_KINDS` (`seal`, stop, and wait writers removed; `prog/{bookkeeping,rows,*_migrate}.py` deleted) | Unit 5 (`74db4398c`, `de0a444ee`) |
| `scripts/engine/room.py` (`desk_cards`, `rulings`, `cards`, `mail_health`) | `Room.desk_cards`, `Room.rulings` (via `Desk`), `Room.cards` (with Desk compatibility), `Room.mail_health` | `desk_cards` and `mail_health` **removed**; `cards` reads `prog_cards` only; `Room.rulings` **rebuilt** as direct RO `desk_rulings` + 4 child tables (`delivery=None`) | Unit 2 2b (`16eec8310`, merged `1c9d6cf80`) |
| `scripts/oc_desk.py` | Running CLI for all `oc.sh desk` commands | **Inactive / unported** on staging: top-level `from engine.seats import Seats` (`:42`) fails on import; `_open_live_desk` (`:335`), `_open_docket_and_mail` (`:346`), `cmd_wake` (`:819`) call legacy `Mail`/`Seats`; `cmd_run` imports deleted `engine.seats.batch` (`:470`, `:503`, `:510`); proxy OpenCode wait imports deleted `engine.meta.opencode.outcome` (`:1737`) | Left for owning F6 / U8-P8 unit |
| `scripts/engine/desk/store.py` & `scripts/engine/desk/sweep.py` | Running Desk authority and 1-minute sweep | **Partially inactive / unported**: `Desk.reader()`/`ruling_to_dict` avoid `seats` imports, but `store.py` has lazy imports of deleted `seats.watch` (`:216`), `Seats` (`:482`), and `seats.batch.confirm_offer` (`:766`) plus legacy `msg_messages`/`("desk","msg")` writes; `sweep.py` reads `seats_batches` (`:50–62`) and imports deleted `engine.meta.index` (`:87`) | Left for owning F6 / U8-P8 unit |
| `scripts/engine/keeper.py`, `scripts/oc_inbox_agent.py`, `scripts/engine/switchboard/watches.py`, `scripts/program_cards.py` (`stop`/`scheduled_wait`/`typed_wait`), `scripts/oc_card.py` (`wait`), `scripts/oc_engine.py` (`desk_health_reading`), `scripts/memory/seats.py` (`start_seat`), `scripts/engine/dk/store.py` | Running on `origin/main` `2e344e4ea` | **Inactive / unported** on staging: import deleted `engine.seats.*` / `engine.meta.*` (`keeper.py:91–99,305–306`; `oc_inbox_agent.py:117`; `watches.py:48–52`; `program_cards.py:1457,1512,1546`; `memory/seats.py:112,153`), call removed `Room.mail_health` (`oc_engine.py:965`), or target retired `dk`/`msg` schemas | Left for their owning Destination 2 units |

## 1. What makes a Mail-bound inbox item visible (Production Before · `origin/main` `2e344e4ea`)

Inbox steers reserve only their display number before external record capture, then commit the item and its Mail
row together through `queue.commit_inbox_enqueue`. The item remains `sending`, bound by integer
`seats_items.mail_id`, until real Mail outcome settlement calls `queue.on_mail_settled` inside the same transaction.
Delivery makes it `new`; withdrawal or return makes it terminal `undelivered`, outside `OPEN` and `KEEP`.
Neither admission nor uncertainty makes an item eligible for a batch or Desk offer. Handled items never reopen.

```mermaid
flowchart LR
    ADMIT["preflight -> reserve n -> external record<br/>atomic seats + msg commit"] --> SENDING["sending + mail_id"]
    SENDING -->|"Mail delivered"| ARRIVE["new + seats.item_arrived"]
    SENDING -->|"Mail withdrawn / returned"| FAIL["undelivered + seats.item_undelivered"]
    ARRIVE --> DISPOSE["inbox disposition -> batch -> Desk offer"]
    MIRROR["Mail outcome writers<br/>Desk -> outgoing batch return -> ingress"] --> ARRIVE & FAIL
    QUESTION["post-commit question identity<br/>message=mail_id + key=inbox:n"] --> DOSSIER["one D-n, preserved across retry"]
```

The three mirrors are independent and declared upfront, not an `if/elif` choice. Outgoing
`batch.on_mail_returned` still owns `seats_batch_replies.message_id`; it is not ingress arrival.
`_upsert_item_row` synchronizes every item's JSON and SQL columns. Queue events have a separate
`SEATS_QUEUE_KINDS` family, with arrival and non-delivery visible in the inbox journal and digest.
Local synchronous check-in / relay / alert / ring items retain guarded `oc_inbox_agent.arrived`; Mail never calls it.
Desk and Docket closure only match a DR `about` on ruling-kind or Desk-sent Mail, never a user's inbox reference.

## 2. The inbox's side: who covers, what is classed how, and the batch window (Production Before · `origin/main` `2e344e4ea`)

The sections above and below start where an item is already in the queue or a batch is already composed. What puts a message there, and what the inbox seat does with it before the engine's Desk start:

```mermaid
flowchart TD
    Sender["A sender: oc.sh steer --manager (bare, `inbox`, or the current primary by number),<br/>a program's reply or finish notice, the allocator's notices"]
    Cover{"oc_managers.current_target / inbox_target:<br/>the inbox role's health in the engine store<br/>(engine.seats.health: covering · starting · overdue · stopped)"}
    Direct["Straight to the primary from the sender, no inbox item<br/>(the table's `at once` rows: a word for Dan, an RTM question · halt,<br/>the tripwire, the allocator's money and runaway kinds, the engine check)"]
    RunInbox["oc_steer.run_inbox -> _enqueue_mail(recipient='role:inbox')<br/>queue.commit_inbox_enqueue: the item and its Mail row in one transaction<br/>`sending` until Mail settles it `new` (queue.on_mail_settled)"]
    Agent["The inbox seat: Inbox-NNN, a standing role (oc.sh inbox_agent)<br/>each message arrives tagged 📥N in its own conversation"]
    Dispo{"The inbox's disposition, in its own turn:<br/>hold N · done N · reply N · rule N"}
    Hold["hold N: delivery_of(item) applies config/delivery.toml<br/>log only -> done · at once -> urgent · else held for the window<br/>the kind that decided is kept on the item (delivery_kind)"]
    Window["engine.seats.batch.advance, once per keeper pass<br/>the window is the table's, 15 minutes, always (policy.window)<br/>one batch out at a time, except what the table sends at once"]
    Compose["compose_batch: one line per item with its reply ADDRESS<br/>the batch row: composed"]
    Offer["offer_to_desk (next section): the Desk's items first;<br/>an urgent batch's copy to Dan goes before the Desk runs"]
    Send["_send: one Mail row to the adopted primary (batch:Bnnnn)<br/>the primary answers in its own chat, one line per item"]
    Read["_read: the reply is read from the primary's conversation by the batch duty<br/>_settle: each line sent verbatim under the primary's label, via Inbox-NNN"]
    Late["20 minutes to a disposition, 10 for a due batch to go out:<br/>past either the inbox reads overdue and messages fall back to the primary"]

    Sender --> Cover
    Cover -->|"the inbox covers, or is starting"| RunInbox --> Agent --> Dispo
    Cover -->|"nobody covers, or the table says at once"| Direct
    Dispo --> Hold --> Window --> Compose --> Offer --> Send --> Read
    Agent -.-> Late
```

- **Who covers.** While an inbox holder covers, or is starting, a program's `oc.sh steer --manager` (bare, or naming the current primary by number) and the allocator's notices reach the inbox seat instead of the primary; a non-Manager cannot bypass it by naming the primary. `oc_steer.run_manager` takes a structured message's class from the delivery table (`delivery_class`) before it chooses, and an `at once` verdict turns the target into the primary. A message bound for the inbox carries `(kinds, verdict)` on its item, so its later `hold` applies the table's class rather than guessing again.
- **The classifier is a table plus the message's text.** `engine.seats.policy.classify(kinds, sender, program)` reads `config/delivery.toml` (12 rows at the pin: 7 `at once`, 1 `log only`, 4 `batch`). The kinds come from `policy.kind_of(sender, text)`: the allocator's headline kinds by a regular expression, a known notice sender's `notice`, a message opening `MESSAGE FOR DAN` / `For Dan` or an `RTM question · halt` by regular expressions, else `None` (free text, which the inbox's own disposition classes). A row's `programs = ["waited on", "critical"]` reads the Manager's `wait-on` mark (`policy.wait_on`, one `seats_waits` row per program) and the allocator queue's critical entries (`policy.critical_programs`, through `Room.allocator_queue`, read at most every five minutes per process).
- **Its fallbacks.** A table that cannot be read classes everything `batch`, "so that it still reaches the Manager", and gives the window Dan's 15 minutes; the keeper reads the table once at its first pass and never again while it lives (`Keeper._table`), and a table it cannot read is the engine check's `table` outage.
- **Items that never ride Mail.** A check-in, a pending relay, an alert or a ring is admitted by `oc_inbox_agent.admit` through `queue.admit` as a local synchronous item. A ring's class is the delivery table's for its event and program: at once (an urgent item the keeper sends to the primary on its next pass; a question ring is offered to the Desk first), batch (held), or log only (journalled).
- **The window.** `_compose` opens a window when items wait without one, and composes at its due time or at once when an item is `urgent`; an item unseen for twice the nudge duty's interval is held as unseen. The 20-minute and 10-minute rules are the inbox's own overdue reading (`oc_inbox_agent.status`).

## 3. The engine's Desk start: detached child, reconciled across passes (Production Before · `origin/main` `2e344e4ea`)

The keeper (`engine.keeper.Keeper`) runs one serial pass every 5 s for every program: intents, Meta, holds, the
Switchboard, recovery, the standing seats' duties, and hourly housekeeping. The inbox role's batch duty
(`engine.seats.batch.advance`) starts Desk offers in a detached transient systemd user unit (`oc-desk-offer-<token>`)
so the pass never waits on `oc.sh desk run` and a keeper restart neither kills a running offer nor loses its folder.

```mermaid
sequenceDiagram
    autonumber
    participant K as Keeper.run_pass, every 5 s
    participant B as batch.reconcile_offers, advance, offer_to_desk
    participant Q as engine store, seats_batches (typed desk_state / offer_token)
    participant U as the wrapper, its own transient unit oc-desk-offer-
    participant R as oc_desk.cmd_run
    participant F as the offer's folder
    K->>B: seats step
    B->>Q: reconcile first: read every unreconciled offering, claimed, accepted or released row with a token
    B->>Q: queue.edit, CAS by token: settle accepted (preserving state+token), stop hung claimed past DESK_TIMEOUT, withdraw dead/unaccepted
    B->>Q: queue.edit, claim a new batch: desk state offering, its token and folder
    Note over Q: every queue.edit writes the typed seats_batches mirror (12-value desk_state, offer_token, desk_run_id)
    B->>U: start the wrapper, never awaited
    K->>K: the pass goes on: returns, watches, duties, one retention step
    U->>F: started with pid, start time and unit name
    U->>R: desk run --batch-file F --offer-token T --offer-role R --offer-batch B --json
    R->>R: modes, Dan's recent turns, allocate Desk-NNN, preallocate eid + first_input_uuid, write run folder
    R->>Q: CAS offering(T) to claimed(T) with run, eid, first_input_uuid and items
    R->>R: start_seat(message_uuid=first_input_uuid), only if the claim held
    R->>Q: CAS claimed(T) to accepted(T) on launch success, or released(T) on SeatError
    U->>F: stdout and stderr, for the pass to read
    U->>F: exit, written whole
    Note over B,Q: confirm_offer (accepted, or atomic claimed to accepted) and withdrawal (claimed to withdrawn) serialize in one queue.edit transaction, enforced by desk rule and desk finish
```

- **Monotonic ownership (CAS on `seats_batches`):** `offer_to_desk` commits `offering` with a UUID `token`, folder
  (`engine/desk-offers/<token>/`, beside the store on WSL ext4) and unit name (`oc-desk-offer-<token>`) before
  spawning `offer_wrapper.py`. `oc_desk.cmd_run` preallocates `eid` and `first_input_uuid`, records `offer: {role,
  batch, token, run}` on the run's `desk_runs` row, executes `offering(T) → claimed(T)` inside `queue.edit` before calling
  `start_seat(..., message_uuid=first_input_uuid)`, and promotes `claimed(T) → accepted(T)` on launch success or
  `released(T)` on `SeatError`. If the claim loses, no seat starts, the run row is marked `withdrawn`, and it exits 1.
  `batch.confirm_offer` is the single shared linearization point (`accepted` → `"ok"`, `claimed` → atomically
  promoted to `accepted` and `"ok"`, else `"withdrawn"`) enforced by `oc_desk.cmd_rule` and
  `oc_desk.cmd_finish`. Hand-started runs record `offer: null` and skip offer
  checks.
- **Reconciliation and timeouts (`batch.reconcile_offers`):** runs first on every pass before composing or sending.
  `accepted` settles Desk items while preserving `desk["state"] == "accepted"`, `token` and `run` so later
  `confirm_offer` calls stay authorized. An `offering` child waits while alive up to `DESK_TIMEOUT` (120 s), or
  `DESK_CLAIM` (180 s) if it never wrote `started`; past that or on a dead wrapper without `exit`, it becomes
  `unknown` and the whole batch goes to the primary. A `claimed` child waits up to `DESK_TIMEOUT` from `claimed_at`;
   if still live past that, the reconciler queries the native Claude or OpenCode receipt for `(session, first_input_uuid)`
  (accepted → promotes to `accepted`, stops the hung unit and removes the folder; else stops the hung unit by name
  and retains the folder). For an inactive/dead `claimed` wrapper, the reconciler queries the same host receipt
  (error waits without incrementing the absence count; two positive absences with the unit inactive CAS
  `claimed(T) → withdrawn`, serialized against `confirm_offer`). Terminal reconciliation stops the wrapper unit by
  name and removes the offer folder; hourly `Seats.housekeeping` prunes unreferenced orphan folders older than a day.
- **The order is kept:** a batch whose only urgent items are the Desk's first (the allocator's notices, a question)
  is offered before the primary sees it; a batch with another urgent item sends its at-once copy first, and the offer
  follows on the sent batch (`_copy_first`, `_owe_note`, `_desk_note`). `OC_ENGINE_SENDS=off` starts no child. An
  `offering` batch never blocks an urgent batch, reply reads, or composing new work.
- **No `writer.lock` or run-folder scan at Desk start:** `oc_desk.main` runs zero repair preamble; `cmd_run` never
  reads older run folders and never touches `writer.lock`.

## 4. The engine's retention, in the same pass (Production Before · `origin/main` `2e344e4ea`)

`Keeper._housekeeping` (`scripts/engine/keeper.py:798–831, :966–975` on `origin/main` `2e344e4ea`; inactive on `d2/part2` `6faeb5fc4` where `engine/meta/*`, `engine/seats/*` except `forks`, and `prog/{bookkeeping,rows}` are deleted) runs at most one ready retention step or hourly piece per keeper pass in round-robin (`_build_housekeeping_slots`). At `2e344e4ea`, the slot registry holds **9 stepped `_RetentionSlot`s** — `seats:recoveries` (7 days), `meta:sessions` (30 days, expression index on `COALESCE(recency, created, 0)`), settled `engine:once` (7 days), `engine:events` (30 days), `mail:retention`, `prog:boom_runs` (30 days), `prog:bookkeeping_items` (90 days), `prog:bookkeeping_journals` (90 days, queuing at most one detached `oc.sh room bookkeeping reclaim` child tracked via `bookkeeping-reclaim.json`), and `alloc:retention` (limit 50, queuing at most one detached `oc.sh room allocator reclaim-artifacts` child) — plus **`6 + len(queue_roles)` isolated `_PieceSlot`s**: each queue-bearing role's `seats:queue:<role>` (`queue.edit` prune), `seats:policy` (`policy.prune`), `seats:offers` (`Seats.prune_offers` / `batch.prune_offer_folders`), `switchboard` (`Switchboard.housekeeping`), `meta:history` (`Meta.housekeeping_history`), `meta:kinds` (`Meta.housekeeping_kinds_step`, 500-row `ap`-ordered batches over the hourly snapshot), and `prog:boom_blobs` (`Boom.sweep_idle_blobs`, queuing detached `oc.sh boom reclaim`). **There is no Marks slot in `_build_housekeeping_slots`** (`engine/mark` has no age-based keeper retention). Each stepped rule deletes at most 500 rows chosen from at most 2,000 bare-index entries in `(age, rowid)` order inside one `BEGIN IMMEDIATE … COMMIT`, resumes after its last examined key, restarts from the oldest key only on exhaustion, and sleeps one hour after a zero-delete cycle.

## 5. The Desk seat's commands (Production Before · `origin/main` `2e344e4ea`)

```mermaid
flowchart TB
    SEAT["the Desk seat, started by desk run"]
    RULE["desk rule"]
    FATE["desk close, confirm, overrule, wipe<br/>cmd_fate"]
    FIN["desk finish"]
    PROXY["desk ask-proxy, Grill Me"]
    PROXYW["Desk.claim_proxy_round -> mark_proxy_dispatched -> record_proxy_answers<br/>one desk transaction per round, claim witness before any host contact"]
    PROXYDB[("desk_proxy_rounds (state claiming|dispatched|answered|abandoned;<br/>proxy_session · round_input_uuid · first_prompt_text · claim witness)<br/>desk_proxy_answers (UNIQUE round_id); rounds/pending.json gone")]
    FIRSTINPUT["oc_seat.record_first_input / finish_first_input<br/>first-input recovery read back from disk before host contact"]
    EVAL["desk_records.evaluate<br/>opens index.sqlite3 read-only (M1)"]
    RULING["Desk.commit_ruling, one atomic (desk, dk, msg) transaction:<br/>desk_rulings + bodies/notes/evidence + the Docket's decision<br/>+ for a delivering outcome its one msg_messages row (kind='ruling', key='desk:DR-…')"]
    FATEW["Desk.record_fate, one (desk, dk, msg) transaction:<br/>desk_ruling_fates + desk_rulings state/authority + the Docket's fate<br/>and the ruling's unsent Mail row superseded or withdrawn"]
    FINW["Desk.finish_run, one (desk, msg) transaction:<br/>the run's transition and its one card_notice Mail row"]
    MAILBOX[("msg_messages: the one outbox every delivering Desk write commits into")]
    READS["desk cards / settled / history / conversation<br/>read-only on Desk.reader, one WAL snapshot"]
    EXPL["desk explain --write-report: report_* update and its desk_seq_log witness<br/>(owed runs stay enrolled while claude-crunch pauses automatic reports)"]
    WAKE["desk wake --at &lt;ISO-UTC&gt;<br/>one kind='wake' Mail row with not_before"]
    L5["level-5 ingest: a detached oc-desk-ingest-&lt;pid&gt;-&lt;hex&gt; child, never awaited"]
    SEAT --> PROXY
    PROXY --> PROXYW
    PROXYW --> PROXYDB
    PROXYW -->|"pre-minted proxy_session + round_input_uuid"| FIRSTINPUT
    FIRSTINPUT -.->|"verified exact receipt dispatches the round"| PROXYW
    PROXYW -->|"later round: its one steer Mail row in the same tx"| MAILBOX
    SEAT --> RULE
    SEAT --> FIN
    SEAT -.-> FATE
    SEAT -.-> READS
    SEAT -.-> EXPL
    RULE --> EVAL --> RULING --> MAILBOX
    RULE -.-> L5
    FATE --> FATEW --> MAILBOX
    FIN --> FINW --> MAILBOX
    WAKE --> MAILBOX
```

`desk close` and the other fates are called by the Manager or Dan's own turn, not only by the seat. `oc_desk.main`
carries no preamble: no command opens the retired ruling files, the old run records or `writer.lock` before its own
work.

| Command | Reads first | Writes | Waits on | When the wait runs out |
|---|---|---|---|---|
| `desk rule` | the draft file; `Mail.require_live()` for a delivering outcome; the run and its accepted item in `desk_runs`/`desk_run_items`; `desk_modes`; the index read-only for the quotation check | `Desk.commit_ruling`: one atomic `(desk, dk, msg)` transaction (the `desk_rulings` row, its bodies/notes/evidence, the Docket's decision and, for a delivering outcome, its one `msg_messages` row); then a detached `oc-desk-ingest-*` | SQLite's write lock (30 s busy timeout on ext4); the ingest is never awaited | a busy timeout surfaces the store error; a withdrawn offer prints `REFUSED: offer withdrawn`, exit 1, zero rows; a Mail authority that is not live exits 75 before anything is written |
| `desk close`, `confirm`, `overrule`, `wipe` (`cmd_fate`) | the ruling row, the caller's attested identity (desk, manager or terminal), the Docket | `Desk.record_fate`: `desk_ruling_fates` + `desk_rulings.state` and `authority_*` + the Docket's fate + the ruling's unsent Mail row superseded or withdrawn, in one `(desk, dk, msg)` transaction | SQLite's write lock (30 s busy timeout) | a busy timeout surfaces the store error; a caller the CLI cannot attest is refused; the Desk cannot override a Manager, Dan or legacy fate |
| `desk finish` | the run and its accepted items, the run's rulings, `config/claude-crunch.json` | `Desk.finish_run`: the run's transition (`state`, `finished_at_ms`, `explain_enrolled_at_ms`) and its one `card_notice` Mail row, in one `(desk, msg)` transaction | SQLite's write lock (30 s busy timeout); the explain is a detached unit it never awaits | a busy timeout surfaces the store error; refused while an accepted item still lacks a ruling (exit 1); an already-finished run is an idempotent retry; a paused automatic report leaves the run enrolled and owed |
| `desk cards --open`, `desk settled --since`, `desk history --since`/`--id`, `desk conversation` | `Desk.reader` (read-only), the partial indexes `desk_rulings_open_cards` and `desk_rulings_settled`, and `_report_view` for history's JSON | read-only | none | N/A |
| `desk wake --at` | the body file; `Mail.require_live()` | one `msg_messages` row `kind='wake'` with `not_before` | its own `not_before` | nothing is sent before it; no shell file, timer or second store is written |
| `desk explain DR-…` | the ruling through the same `Desk.reader` read as `desk history --id` | read-only | none | a missing id prints `· no such ruling` and exits 1; no caller gate, report configuration or writer is consulted |
| `desk explain --write-report [DR-…]` | the enrolled runs (`desk_runs.explain_*`) or the named rulings, the ruling's report, `claude_crunch.policy()` (`config/claude-crunch.json` absent at `2e344e4ea`, so automatic reports are enabled unless restored) | `desk_rulings.report_*` and its `desk_seq_log` witness | the report model's turn | `desk_reports_auto: false` leaves every enrolled run owed; named ids still run |
| `desk run` | modes, Dan's recent turns; CAS `offering(T) → claimed(T)` when offered | the run row, `batch.json`/`conversation.md` and the seat's drafts scratch, CAS `claimed(T) → accepted(T) \| released(T)` | the seat's start (`message_uuid=first_input_uuid`) | lost claim → exit 1, no seat started, the run row `withdrawn`; `SeatError` → exit 3, `released`, recorded on the run |

**Where the Desk's writes queue: the Mail mailbox.** A delivering ruling, a card notice and a wake are each one
`msg_messages` row committed inside the same transaction as their Desk rows (`("desk","msg")`, or
`("desk","dk","msg")` when the Docket is in play) under a `desk:…` key, so `Mail.send` returns the stored row on a
retry and a settled or torn-down row is never resurrected. `MailWorker` (one worker per backend, `oc-mail-*`) takes the
row, re-resolves the recipient and pins the holder inside its own `BEGIN IMMEDIATE`, sends, and settles through
`Mail.settle`, whose `mirror_mail` projects `project_delivery_state` (`pending`, `delivered`, `uncertain`,
`superseded`, `held`/`returned`) back onto `desk_rulings` and the sequence witness. A recipient who can no longer take
the row leaves it `held`/`returned`; a fate supersedes an unsent row rather than re-sending it. Nothing writes
`requests/active/` or `open-cards.json`, and the retired `desk_deliveries` rows are never claimed, retried or spawned.

**Post-W2-C production state (`origin/main` `2e344e4ea`):** `Desk.commit_ruling` and `Desk.finish_run` commit the
Desk rows and the ruling's `msg_messages` row (`kind='ruling'`, `when='now'` by default, `--when idle` the explicit
opt-in, `key='desk:…'`, `wake_landed=0`) in ONE atomic `("desk", "msg")` (or `("desk", "dk", "msg")`) transaction, and
the delivery state the Desk prints is read back from `engine.desk.{message_key, delivery_valid, project_delivery_state,
mirror_mail}` (the `round(s*1000)` sequence witness and `desk_seq_log`, including `'held'` and `'returned'`).
`DeliverySeam`, `engine/desk/delivery.py`, `engine/desk/migrate.py`, `oc_desk.cmd_deliver`,
`Desk.resolve_legacy_delivery`, and the sweep's delivery loop are retired; `desk_deliveries` is in `RETIRED_TABLES`
with `desk_rulings` and `desk_runs` foreign keys cleaned up; the offer-transfer, explain-run, and abandoned-run sweep
work stays. A deferred Desk wake is a row — `oc.sh desk wake --at <ISO-UTC>` sets `not_before` — never a
`desk-wakes/*.sh` file. *(On staging `d2/part2` `6faeb5fc4`, `Mail` is rebuilt on core `state.messages` and legacy
`msg` is marked `retired` in `SCHEMA_CODE_VERSIONS`; see §0.)*

## Where it is fragile in Production Before (`origin/main` `2e344e4ea`)

- **Meta's hourly snapshot read still stalls one pass:** while E3.2 bounds every retention and record-carrier write transaction to <= 500 rows per pass, the once-hourly `records.read_snapshot` read of the ~260 MiB Workflowy JSON snapshot off `/mnt/c` still runs inside one keeper pass (~5–7 s). *(On `d2/part2` `6faeb5fc4`, `engine/meta/*` is deleted and `Keeper` is inactive; see §0.)*

Code (Production Before at `origin/main` `2e344e4ea`; items marked `[deleted on d2/part2]` or `[inactive on d2/part2]`
follow §0 at `6faeb5fc4`): `scripts/engine/keeper.py` (`Keeper`, `Keeper.run_pass`, `Keeper._housekeeping`) `[inactive on d2/part2]`,
`scripts/engine/seats/batch.py` (`advance`, `_send`, `offer_to_desk`, `_offer`, `_desk`, `reconcile_offers`,
`confirm_offer`, `claim_offer`, `accept_offer`, `release_offer`, `prune_offer_folders`, `DESK_TIMEOUT`,
`DESK_CLAIM`) `[deleted on d2/part2]`, `scripts/engine/seats/offer_wrapper.py` `[deleted on d2/part2]`,
`scripts/engine/seats/policy.py` `[deleted on d2/part2]`, `scripts/engine/seats/queue.py` `[deleted on d2/part2]`,
`scripts/engine/seats/__init__.py` (`Seats.housekeeping`, `Seats.prune_offers` `[deleted on d2/part2; exports forks only]`),
`scripts/engine/meta/index.py` & `scripts/engine/meta/rules.py` `[deleted on d2/part2]`,
`scripts/oc_steer.py` (`run_inbox` `[deleted on d2/part2]`),
`scripts/oc_inbox_agent.py` `[inactive on d2/part2]`,
`scripts/oc_desk.py` (`main`, `cmd_run`, `cmd_status`, `cmd_rule`, `cmd_fate`, `cmd_finish`, `cmd_wake`, `cmd_cards`,
`cmd_settled`, `cmd_history`, `cmd_explain`, `cmd_conversation`, `cmd_mode`, `cmd_ask_proxy`, `cmd_sweep`,
`cmd_import_legacy`, `ingest_level5`) `[inactive on d2/part2]`,
`scripts/engine/desk/` (`Desk`, `sweep`, `delivery_valid`, `project_delivery_state`, `mirror_mail`, `message_key`) `[partially inactive on d2/part2; schema desk:3 kept]`,
`scripts/engine/msg/` (`Mail` `[rebuilt on d2/part2 over core state.messages]`, `MailWorker`),
`scripts/memory/l45_files.py`, `scripts/memory/retention.py` (`trim_desk_runs`).
