# The Desk's ruling store, read paths, and sibling scan patterns

**Beacon tags:** `opc-desk-rulings` (this focused slice: the Desk ruling store's live
writers, the Mail mirror, readers, and the Level-5 search cache derived from it), beside
`opc-memory` ([memory stores](opc-memory.md), [Desk start & commands](opc-desk.md)),
`opc-export` ([nexus-data lock](opc-export.md)), and `opc-desk-delivery`.
**Drawn from:** `erd/post-flip-train-s1` at `ef083cd7` (2026-12-10), carrying the `main`
baseline at `d1010077` (post-D-4 cutover): Desk rulings live in the engine's one SQLite
store (`engine.sqlite3`, module `desk`), and the retired Git ruling files are read-only
history under `nexus-data/memory/archive/rulings-pre-db/` (with
`desk-modes-pre-db.yaml`).
**Scope:** where Desk rulings and card notices are written, queued, delivered, and read
after D-4: the `desk_*` tables and their `engine.desk` API (`scripts/engine/desk/`), the
Level-5 search cache derived from them (`index.sqlite3`, 730-day window), every live caller
in `oc_desk.py`, `l45_files.py` and the App's `DeskHistory`, and the Mail delivery seam. The
pre-cutover design history and its deletion tests live in the program record ([ap:TE5SN4])
and the cleared design [ap:3TBSI8] rev 9.

## What the cutover changed

- **One authority.** `desk_*` tables in the engine SQLite database own rulings, runs,
  delivery rows, modes, counters, fates, and the immutable `desk_seq_log` witness. No Desk
  command reads or writes the retired Git ruling store, and the pre-cutover local ruling
  cache is gone.
- **No nexus-data writer path for Desk.** Rulings no longer commit through
  `MemoryWriter`/`writer.lock`; the shared `seats_batches` offer latch is transferred into
  `desk_runs.offer_accepted_at_ms` by `oc-desk-sweep.timer`.
- **One derived copy.** `index.sqlite3` Level 5 (730-day retention) is rebuilt from
  `desk_*` by `l45_files.ingest_rulings`; it is never authority.
- **One delivery seam, now Mail.** W2-C retires `engine.desk.delivery.DeliverySeam` (and
  `engine/desk/migrate.py`): `commit_ruling`/`finish_run` commit the ruling's `msg_messages`
  row in the same literal `("desk","msg")` outbox transaction as their Desk rows, and
  `desk_rulings.delivery_state` mirrors the Mail state; `MailWorker` is the only native sender.
- **One ruling identity across Mail and the Desk.** `_ruling_id_from_mail(about, key)` in
  `mirror_mail`, `delivery_valid` and `adapt_desk_valid` resolves a W3-A ruling's Mail row
  (its `about = D-n` / `about = DR-…` / `key = 'desk:ruling:' || rid`) to the Desk row, so
  delivery, withdrawal, moot settlement and program seal all converge one
  `desk_rulings.delivery_state` (never a second truth in `msg_messages`). `Docket.instruction_valid`
  and the mailbox's `desk_valid` both reject `withdrawn`/`closed` and a
  `closing in ("withdrawn", "wiped", "program_sealed", "moot")` fate.
- **One atomic moot.** `oc.sh room decide close <D-n|DR-…> --closing moot` settles both
  `state IN ('active','confirmed')` rulings and any `state IN ('pending','held')` Mail row in
  one `("dk","desk","msg")` transaction: all seven `CLOSINGS` map CHECK-safely onto
  `desk_ruling_fates` (including `wiped` and `program_sealed`), Dan > Manager > Desk rank
  (with `legacy_fate`) decides, `by='engine'` is never written into `authority_actor`/`actor_kind`,
  and a repeat is idempotent. `Desk.record_fate` withdraws any full fate, including
  `docket=None`/`decision_id=None` (`mirror_desk=False`), and `Mail.withdraw` refuses
  `state IN ('active','confirmed')` Desk rulings (C13) instead of splitting truth.
- **One seal convergence.** `ProgRecords.seal` opens `("prog","seats","msg","dk","desk")`;
  `Mail.return_for_seal` routes unaddressable senders safely (`engine`/`system`/`program:…`
  skipped, `dan`/`desk`/non-canonical senders to `manager`), and `Docket.close_for_seal`
  supersedes exactly the program-bound `outcome IN ('settled','going-ahead','decided','returned')`
  rulings 1:1, leaving open `to-dan`/`to-manager` cards untouched and stranding no `'pending'`.
- **Invariants kept.** `Store.write(module)` single-module-per-transaction isolation and
  `Store.read_snapshot()`; Program Core (`meta_*`) strictly read-only; `ProgramCards` the
  sole local card writer; no blind resend, and a pending Mail row a fate supersedes is
  withdrawn, never re-sent; zero Desk I/O on the 5 s `Keeper.run_pass` or read-only
  `oc-engine-check.timer`.

### Store architecture (1 authority + 1 derived search cache)

```mermaid
flowchart TB
    subgraph WRITERS["Desk writers (zero nexus-data writer.lock, zero run-folder scans)"]
        RUN["oc_desk.cmd_run<br/>CAS offer claim -> desk_runs + desk_run_items + desk_counters"]
        RULE["oc_desk.cmd_rule<br/>existing-ruling retry check first -> open_reader quote check -> confirm_offer latch -> one atomic (desk, dk, msg) tx -> Mail row -> detached L5 kick"]
        FIN["oc_desk.cmd_finish<br/>confirm_offer -> indexed run check -> card_notice Mail row in the same tx -> enroll explain"]
        FATE["oc_desk.cmd_fate (close/confirm/overrule/wipe)<br/>atomic desk_rulings + desk_ruling_fates (R6 actor/rev) +<br/>answered/overruled/wiped supersede unsent deliveries &amp; empty card_notice + desk_seq_log"]
        EXP["oc_desk.cmd_explain --write-report + _ExplainCard<br/>indexed desk_runs_explain_pending -> report_* update + desk_seq_log"]
        MODE["oc_desk.cmd_mode<br/>desk_modes primary-key write"]
        SWEEP["oc-desk-sweep.timer (1 min, watched by oc-engine-check JOBS)<br/>fast indexed scan only -> offer-acceptance transfer + spawns detached units:<br/>oc-desk-explain · abandoned-run check"]
    end

    subgraph SHARED["Engine Room shared SQLite DB (WSL ext4, WAL, synchronous=FULL, Group A online backup)"]
        SEATS[("seats_* (module 'seats')<br/>seats_batches: batch.confirm_offer latch on typed desk_state / offer_token / offer_accepted_at_ms;<br/>seats.prune_queue retains accepted offer until desk_runs.offer_accepted_at_ms set")]
        subgraph DESKMOD["desk_* slice (module 'desk', scripts/engine/desk/)"]
            HOT[("Hot operational tables<br/>desk_rulings (PK ruling_id, partial UNIQUE live_item(run_id,item_ref),<br/>partial idx open_cards & settled, UNIQUE updated_seq,<br/>nullable FK decision_id -> Docket)<br/>desk_seq_log (immutable PK seq -> chain_hash witness)<br/>desk_runs (offer_accepted_at_ms, partial idx pending_acceptance) · desk_run_items<br/>desk_proxy_rounds · desk_proxy_answers (P4 typed Grill Me; UNIQUE round_id)<br/>desk_deliveries DROPPED at W2-C (its Mail rows are msg_messages)<br/>desk_modes · desk_counters (cutover_state) · desk_import_errors")]
            COLD[("Cold payload & audit tables (same DB, same tx)<br/>desk_ruling_bodies · desk_ruling_notes<br/>desk_ruling_evidence · desk_ruling_fates")]
        end
        META[("meta_* (Program Core: strictly read-only)<br/>dk_* (W3-A Docket: desk_run_items.decision_id and desk_rulings.decision_id)<br/>durable meta_program_truth / meta_leg_landings stay outside meta.index.TABLES")]
    end

    subgraph DERIVED["Derived search & vector cache (~/.cache/.../memory/, ext4)"]
        IDX[("index.sqlite3 (M1: 730-day L5 window, read-only open_reader)<br/>docs(level=5, path='desk:DR-...'), chunks, fts_l5, vec, edges<br/>watermark: l5_desk_store_id + l5_desk_seq + l5_desk_chain_hash")]
    end

    subgraph FROZEN["Read-only pre-cutover history (archived at the cutover)"]
        GIT[("nexus-data/memory/archive/rulings-pre-db/<br/>pre-cutover DR-*.md files (git mv preserves full history;<br/>fences update writers; drain + caller transition exclude create writers; zero new Desk commits)")]
    end

    subgraph READERS["Ruling readers (one shared Python API: engine.desk via Store.read_snapshot)"]
        CARDS["cmd_cards --open<br/>partial index desk_rulings_open_cards: O(k_open + log N)"]
        SETTLED["cmd_settled --since<br/>partial index desk_rulings_settled: O(k_window + log N)"]
        HIST["cmd_history --since | --id + App DeskHistory<br/>written_at_ms / PK lookup: O(k_window + log N)"]
        L5ING["l45_files.ingest_rulings (15 min timer + detached kick)<br/>Store.read_snapshot() verifies desk_seq_log[l5_seq].chain_hash:<br/>incremental O(k_changed + log N) · 730-day keyset+eligibility rebuild O(k_window + log N)"]
        MEM["oc.sh mem search / show / walk<br/>M1 store.open_reader(cfg)"]
    end

    MAIL[["engine.msg.Mail + MailWorker (W2-C's one delivery seam)<br/>commit_ruling/finish_run commit the ruling's msg_messages row in the same (desk,msg) tx;<br/>desk_rulings.delivery_state mirrors it; MailWorker -> Door.send_prepared -> Door.look"]]

    RUN -->|"1. seats tx: claim/accept"| SEATS
    RUN -->|"2. desk tx"| HOT
    RULE -->|"1. seats tx: confirm_offer latch"| SEATS
    RULE -->|"2. one atomic desk tx"| HOT
    RULE -->|"same desk tx"| COLD
    RULE -->|"read-only quote check"| IDX
    RULE -->|"3. bound-target Mail row"| MAIL
    MAIL -->|"receipt + desk_seq_log"| HOT
    RULE -.->|"4. detached non-blocking kick"| L5ING
    FIN -->|"confirm_offer"| SEATS
    FIN --> HOT
    FIN -->|"card_notice Mail row"| MAIL
    FATE --> HOT
    FATE --> COLD
    EXP --> HOT
    MODE --> HOT
    SWEEP -->|"spawn detached explain"| EXP
    SWEEP -.->|"partial index read + offer transfer"| HOT
    SWEEP -.->|"read-only seats_batches check"| SEATS

    CARDS -.->|"Store.reader()"| HOT
    SETTLED -.->|"Store.reader()"| HOT
    HIST -.->|"Store.reader()"| HOT
    HIST -.->|"cold join"| COLD
    L5ING -.->|"Store.reader() desk_seq_log + updated_seq"| HOT
    L5ING -.->|"structured notes & evidence"| COLD
    L5ING -->|"under ingest.lock"| IDX
    MEM -.->|"open_reader (RO)"| IDX
    META -.->|"future Docket reads"| HOT
```

### Write and read sequence

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller (Desk seat, Manager, App)
    participant D as oc_desk.py
    participant API as engine.desk (Store / WAL ext4)
    participant S as seats_batches (confirm_offer on typed desk_state / offer_token)
    participant DEL as Mail (msg_messages + MailWorker)
    participant I as index.sqlite3 (L5 derived)

    Note over C,I: Write path (desk rule) — zero writer.lock, zero 9P glob, zero sync L5 wait
    C->>D: oc.sh desk rule --run DK-... --file draft.yaml
    D->>I: store.open_reader(cfg) (read-only quote evaluation; no write lock)
    D->>S: batch.confirm_offer(store, offer) if offer_accepted_at_ms IS NULL (irreversible CLAIMED -> ACCEPTED latch)
    D->>API: BEGIN IMMEDIATE (desk, dk, msg, <5 ms on ext4):<br/>check desk_run_items.ruling_id first (idempotent retry before active-run gate);<br/>on new issue: verify active run & offer_accepted_at_ms, bump desk_counters,<br/>INSERT desk_rulings + bodies/notes/evidence + its msg_messages row + desk_seq_log(seq, chain_hash),<br/>UPDATE desk_run_items.ruling_id -> COMMIT
    opt outcome delivers (TO_PROGRAM or to-manager)
        D->>DEL: the ruling's one msg_messages row (kind='ruling') commits inside the same (desk,msg) tx; MailWorker -> Door.send_prepared -> Door.look performs the native send
        DEL-->>D: Mail state (pending | delivered | uncertain | returned) mirrored onto desk_rulings.delivery_state
        D->>API: desk_rulings.delivery_state + desk_seq_log -> COMMIT
    end
    D--)I: spawn detached oc-desk-ingest-<id> (non-blocking; 15-min timer backstop pulls updated_seq > l5_desk_seq)

    Note over C,I: Read paths — O(k + log N) forever, single WAL snapshot (Store.read_snapshot)
    C->>D: oc.sh desk cards --open
    D->>API: Store.read_snapshot() (trusted BEGIN DEFERRED, _READ_ONLY SQL):<br/>partial index desk_rulings_open_cards + bodies/notes join -> COMMIT
    C->>D: oc.sh desk settled --since 24h
    D->>API: Store.read_snapshot(): partial index desk_rulings_settled (written_at_ms >= cutoff) -> COMMIT
    C->>D: oc.sh mem ingest --levels 5
    I->>API: Store.read_snapshot(): verify (store_id, desk_seq_log[l5_seq].chain_hash) -> SELECT WHERE updated_seq > l5_desk_seq ORDER BY updated_seq LIMIT B
```

### Moot settlement and seal convergence (one ruling identity)

Every path that ends a ruling's life writes the same `desk_rulings.delivery_state` in the same transaction as its
Mail row and its Docket fate; nothing is left for a sweeper to reconcile, and a repeat is a no-op.

```mermaid
flowchart LR
    subgraph CALLERS["One command family · one rank"]
        MOOT["oc.sh room decide close<br/>D-n | DR-… --closing moot"]
        SEAL["ProgRecords.seal<br/>oc_seal / oc_room / App SealQueue"]
        FATE["oc.sh desk fate<br/>close · confirm · overrule · wipe"]
        WD["oc.sh room withdraw M-n"]
    end
    subgraph TX["engine.sqlite3 · one BEGIN IMMEDIATE"]
        DK["Docket.close / close_for_seal<br/>('dk','desk','msg')<br/>active+confirmed · all 7 CLOSINGS<br/>Dan &gt; Manager &gt; Desk · idempotent"]
        DR[("desk_rulings.delivery_state<br/>'withdrawn' · 'superseded' · 'returned'")]
        MSG[("msg_messages state<br/>pending/held withdrawal (mirror_desk=False)<br/>returned routing skips engine/system/program:")]
        FATES[("desk_ruling_fates<br/>CHECK-safe mapping<br/>by='engine' never an actor")]
    end
    LOOK["Instruction validity<br/>Docket.instruction_valid + desk_valid<br/>reject closed/moot/withdrawn"]
    MOOT --> DK
    SEAL --> DK
    FATE -->|"full fate, docket=None allowed"| DR
    WD -->|"C13: refuses active/confirmed Desk ruling"| MSG
    DK --> DR & MSG & FATES
    DR --> LOOK
    MSG --> LOOK
```

## The curated slice (`opc-desk-rulings`)

Forty-six symbols carry `opc-desk-rulings` (43 production entry points plus 3 acceptance-test
entry points), kept alongside `opc-memory` / `opc-export` / `opc-desk-delivery` /
`opc-engine` where already present.

| File | Symbols |
|---|---|
| `scripts/engine/desk/store.py` | `Desk`, `ruling_to_dict`, `message_key`, `delivery_valid`, `project_delivery_state`, `mirror_mail`, `claim_proxy_round`, `record_proxy_answers` |
| `scripts/engine/desk/schema.py` | `ensure` |
| `scripts/engine/desk/sweep.py` | `sweep` |
| `scripts/oc_desk.py` | `cmd_run`, `cmd_rule`, `cmd_finish`, `cmd_cards`, `cmd_settled`, `cmd_history`, `_report_view`, `_ExplainCard`, `cmd_explain`, `cmd_mode`, `cmd_fate`, `ingest_level5`, `proxy_context`, `main` |
| `scripts/memory/l45_files.py` | `ruling_document`, `_rebuild_rulings`, `ingest_rulings` |
| `scripts/memory/formats.py` | `render_ruling`, `parse_ruling_file` |
| `scripts/memory/retention.py` | `prune`, `trim_desk_runs` |
| `scripts/memory/store.py` | `open_index`, `open_reader`, `Index.commit` |
| `scripts/memory/claims.py` | `read_topics`, `cmd_claim_add` |
| `scripts/oc_mem.py` | `status_data`, `main` |
| `scripts/oc_engine.py` | `desk_health_reading` |
| `transcription-pane/desk_history.py` | `DeskHistory` |
| `scripts/test_pre_d4_lg58_lg59_acceptance.py` | `test_lg58_locks_hold_run_lock_exclusively_and_release`, `test_lg58_real_four_lock_acquisition_order`, `test_lg59_program_bar_preserves_custom_mode_without_yaml` |
