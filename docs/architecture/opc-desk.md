# The Desk: its start from the engine, its ruling, fate and finish paths

**Beacon tags:** `opc-desk-delivery` (the engine's side: the inbox batch, its offer to the Desk, the keeper's pass),
`opc-memory` (the Desk's commands in `scripts/oc_desk.py`), with `opc-engine` for the keeper and its store, and
`opc-mail` for the mailbox every ruling is committed to (the Desk itself takes no `writer.lock` since the D-4 cutover;
the exporter's own turn on it: [opc-export](opc-export.md)). The memory's stores: [opc-memory](opc-memory.md).
**Drawn from:** committed `erd/post-flip-train-s1` at `ef083cd7` (2026-12-10), carrying the `main` baseline at
`d1010077` (post-D-4 cutover, M1's read-only index open included), plus W2-B's Desk cutover:
`Desk.commit_ruling`/`Desk.finish_run` write their Desk rows and the ruling's `msg_messages` row in ONE
`("desk", "msg")` transaction, and every migrated sender stays fail-closed (`exit 75`) behind
`msg_counters.cutover_state` until W2-C.
This is the architecture as it is, faults included; it draws no planned fix.
**Scope:** how a batch of inbox items reaches a Desk seat (the engine's Desk start), what the Desk's commands write
and read (`desk rule`, `desk close` and the other fates, `desk finish`, `desk cards --open`, `desk settled`,
`desk history`, `desk wake`, `desk explain`), where their writes queue, and the engine's retention, which runs in the
same keeper pass. How the Desk rules: `docs/memory.md`, *The Desk acts as the Manager*.

## What makes a Mail-bound inbox item visible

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
    QUESTION["post-commit question identity<br/>message=mail_id + key=inbox:n"] --> DOSSIER["one D-n, preserved across retry and reconciliation"]
```

The three mirrors are independent and declared upfront, not an `if/elif` choice. Outgoing
`batch.on_mail_returned` still owns `seats_batch_replies.message_id`; it is not ingress arrival.
`_upsert_item_row` synchronizes every item's JSON and SQL columns. Queue events have a separate
`SEATS_QUEUE_KINDS` family, with arrival and non-delivery visible in the inbox journal and digest.
Local synchronous check-in / relay / alert / ring items retain guarded `oc_inbox_agent.arrived`; Mail never calls it.
Desk and Docket closure only match a DR `about` on ruling-kind or Desk-sent Mail, never a user's inbox reference.

Historical `sending` rows use the explicit, lazy-loaded `room inbox reconcile` read-only plan and reviewed CAS
apply only through an existing durable `mail_id`. A missing binding stays unbound and not known. There is no
time/text matcher or scan of handling records, and no inferred dismissal. It preserves handled work and `D-n`
identities, never resends and never creates a binding.
The operational `W5-B.9-OP` pass remains separately gated after publication and verified live activation.

## The engine's Desk start: detached child, reconciled across passes (P3 E3.1)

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

## The engine's retention, in the same pass

`Keeper._housekeeping` runs at most one retention step or one hourly piece per keeper pass in round-robin (P3 [ap:Y1I5DT] rev 2.6 §E3.2). The age-pruned tables — `seats_recoveries` (7 days), `meta_sessions` (30 days, expression index on `COALESCE(recency, created, 0)`), settled `engine_once` (7 days) and `engine_events` (30 days) — each delete at most 500 rows chosen from at most 2,000 bare-index entries in `(age, rowid)` order inside one `BEGIN IMMEDIATE … COMMIT`, evaluating eligibility (`busy`, the program filter, `settled`, `state <> 'sending'`) inside the deleting transaction. Each rule resumes after its last examined key, restarts from the oldest key only when it reaches its end (never on a clock), and sleeps one hour after a cycle that deleted nothing. Each role's `queue.edit` prune, `policy.prune`, `Seats.prune_offers` (`batch.prune_offer_folders`), `Switchboard.housekeeping`, `Meta._history_facts` and Meta's kinds-and-carriers pass each run in a pass of their own (Meta's kinds inserts and carrier updates are stepped in 500-row `ap`-ordered batches over one hourly snapshot's compact carrier map; the once-hourly snapshot JSON read still runs on one pass).

## The Desk seat's commands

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
    EXPL["desk explain: report_* update and its desk_seq_log witness<br/>(owed runs stay enrolled while claude-crunch pauses automatic reports)"]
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
| `desk explain [DR-…]` | the enrolled runs (`desk_runs.explain_*`) or the named rulings, the ruling's report | `desk_rulings.report_*` and its `desk_seq_log` witness | the report model's turn | `desk_reports_auto: false` leaves every enrolled run owed; named ids still run |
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

**W2-B: the ruling's delivery is a mailbox row, not a seam.** `Desk.commit_ruling` and `Desk.finish_run` commit the
Desk rows and the ruling's `msg_messages` row (`kind='ruling'`, `when='now'` by default, `--when idle` the explicit
opt-in, `key='desk:…'`, `wake_landed=0`) in ONE atomic `("desk", "msg")` transaction, and the delivery state the Desk
prints is read back from `engine.desk.{message_key, delivery_valid, project_delivery_state, mirror_mail}` (the
`round(s*1000)` sequence witness and `desk_seq_log`, including `'held'` and `'returned'`). The retired owners are
`DeliverySeam` and `engine/desk/delivery.py`, `oc_desk.cmd_deliver`, `Desk.resolve_legacy_delivery` and the sweep's
delivery loop; the offer-transfer, explain-run and abandoned-run sweep work stays, and `desk_deliveries` is dropped
at W2-C. A deferred Desk wake is now a row — `oc.sh desk wake --at <ISO-UTC>` sets `not_before` — never a
`desk-wakes/*.sh` file.

## Where it is fragile today

- **Meta's hourly snapshot read still stalls one pass:** while E3.2 bounds every retention and record-carrier write transaction to <= 500 rows per pass, the once-hourly `records.read_snapshot` read of the ~260 MiB Workflowy JSON snapshot off `/mnt/c` still runs inside one keeper pass (~5–7 s).

Code: `scripts/engine/keeper.py` (`Keeper`, `Keeper.run_pass`, `Keeper._housekeeping`),
`scripts/engine/seats/batch.py` (`advance`, `_send`, `offer_to_desk`, `_offer`, `_desk`, `reconcile_offers`,
`confirm_offer`, `claim_offer`, `accept_offer`, `release_offer`, `prune_offer_folders`, `DESK_TIMEOUT`,
`DESK_CLAIM`), `scripts/engine/seats/offer_wrapper.py`, `scripts/engine/seats/__init__.py` (`Seats.housekeeping`,
`Seats.prune_offers`), `scripts/engine/meta/index.py` (`prune`), `scripts/oc_desk.py` (`main`, `cmd_run`,
`cmd_status`, `cmd_rule`, `cmd_fate`, `cmd_finish`, `cmd_wake`, `cmd_cards`, `cmd_settled`, `cmd_history`,
`cmd_explain`, `cmd_conversation`, `cmd_mode`, `cmd_ask_proxy`, `cmd_sweep`, `cmd_import_legacy`, `ingest_level5`),
`scripts/engine/desk/` (`Desk`, `sweep`, `delivery_valid`, `project_delivery_state`, `mirror_mail`, `message_key`),
`scripts/engine/msg/` (`Mail`, `MailWorker`), `scripts/memory/l45_files.py`, `scripts/memory/retention.py`
(`trim_desk_runs`).
