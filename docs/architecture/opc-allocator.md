# The seat allocator: one typed store, one writer, one way to publish

**Beacon tags:** `opc-allocator` (the live path, the deterministic look engine and its cockpit) and
`opc-allocator-agent` (the standing role and its shims). Related:
[Neon quota](opc-neon-usage.md) (`opc-neon-usage`) for Neon's account evidence,
[stores](opc-stores.md) (`opc-stores`) for the usage ledger the meters read,
[data map](opc-data-map.md) (`opc-data-map`) for the `alloc_*` and `msg_*` tables,
[optimizer clock](opc-optimizer-clock.md) (`opc-optimizer-clock`) for the pass that reads
`Room.allocator`, [addressing](opc-addressing.md) (`opc-addressing`) for the Mail address a
steer travels on, and [agents and prompts](opc-agents-prompts.md) for the one agent catalog behind the
compiled seat map.

**Scope:** where the harness keeps every allocator fact and who may change it. All of it — Dan's
queue, holds, spikes, ladders, directives, actuations, prices, artifacts and cockpit notices — lives
in one `engine.sqlite3` schema behind one fail-closed `Room` / `Store` API. Nothing operational is
read from Workflowy YAML, from a second SQLite file or from a state file: the two Workflowy pages are
strictly one-way displays written after a commit.

## As-built

```mermaid
flowchart TD
    Keeper["engine keeper (oc-engine.service, 5 s)<br/>standing Allocator-NNN 50 m wake · Allocator.reconcile_step<br/>_RetentionSlot alloc:retention (SQLite only) · detached reclaim-artifacts"]
    Agent["standing Allocator-NNN & Dan CLI<br/>oc.sh room allocator queue|holds|spikes|ladders|directive commit|actuation|set<br/>typed subtype text rows (no policy-only state assumption)<br/>one path: optional --message-file · deterministic ids · zero-DDL dry run<br/>Preserve Room errors; stale JSON/text → exit 75<br/>Dry-run and mirror readers check floors BEFORE domain SQL"]
    QueueCLI["oc_allocator_queue (thin CLI/lifecycle adapter)<br/>checks Room.holds pre-flight + inside BEGIN IMMEDIATE"]
    Writer["scripts/engine/alloc/ (SOLE WRITER: Allocator)<br/>writer-only DDL · idempotency-first commit_directive_and_notify<br/>(atomic (alloc,msg) · policy-first in-tx · in-tx compose_steer)<br/>3-phase external actuation + resolve · SPEND_OVERLAP checkpoint"]
    DB[("engine.sqlite3 (17 alloc_* tables)<br/>policy · look_state (+loop/spend_seen/ladders_rev/budget_rev)<br/>queue (+ledgers) · holds+blockers · spikes+programs+families<br/>ladders+rungs (tier+company_facing) · directives (ON DELETE SET NULL)<br/>actuations (policy_committed|mail_delivered|mail_failed|applied)<br/>price_runs+cells · artifacts · notices")]
    Mail[("engine.sqlite3 msg_* outbox<br/>ONE (alloc, msg) transaction")]
    Steer["oc.sh steer [ap:PROG] --allocator<br/>REFUSED exit 2 (program targets blocked;<br/>--manager --allocator kept for inbox notices)"]
    Mirrors["Workflowy [ap:153CP4] & [ap:UM3CSW]<br/>STRICTLY ONE-WAY post-commit mirrors<br/>(per-page flock re-reads latest WAL generation)"]
    Ledger[("usage.sqlite + meters<br/>(read-only)")]
    Room["Room.allocator* (ONE WAL read generation)<br/>present_core for closure · present_extended for 15 tables"]
    Posture["oc_posture (build_posture · hold_release · spike_state)"]
    EngineCallers["seats/policy (SQLite only) · switchboard/admission<br/>(SQLite queue+ladders; read_bands subprocess retained)"]
    Start["seat starts: oc_seat_posture (overlay_scope=None)<br/>boom/Desk: oc_view_research (overlay_scope='boom')"]
    Loop["deterministic look engine (oc_allocator_loop + undo)<br/>compile · demand · price · plan (Cap/Lookback/Enum refs)<br/>typed tuple price and forecast keys only; all 5 LG-281 shims deleted"]
    Codec["allocator_stability/frozen.py canonical/dump/load<br/>one tagged tuple-key JSON boundary with typed restore<br/>ordinary tag-leading string keys escaped; no packed-key fallback"]
    Cockpit["oc_allocator_cockpit → Room.allocator_report (allocator_report/1)<br/>typed alloc_notices & alloc_artifacts; zero regex reparsing"]
    Migrate["oc.sh room allocator import-w6 (ONE-TIME anti-clobber)<br/>isolated legacy YAML / crunch / actions.sqlite3 / state.json import"]

    Keeper -->|"reconcile_step + prune_step"| Writer
    Keeper --> Agent
    Agent --> Writer
    Agent -. "refused · exit 2" .-> Steer
    QueueCLI --> Writer
    Migrate -.->|"one-time --apply"| Writer
    Writer --> DB
    Writer -->|"post-commit flock re-read"| Mirrors
    DB --> Room
    Ledger --> Posture
    Room --> Posture
    Room --> EngineCallers
    Room --> Start
    Room --> Loop
    Loop <-->|"saved look / problem / replay JSON"| Codec
    Ledger --> Loop
    Loop -->|"commit_directive_and_notify · commit_look_checkpoint"| Writer
    Writer --> Mail
    Room --> Cockpit
```

### The seventeen tables

`alloc_program_policy` and `alloc_look_state` are the two core tables every seat start already read;
the other fifteen are the extended generation, present only on an admitted store
(`imported_w6_at IS NOT NULL`): `alloc_queue`, `alloc_holds`, `alloc_hold_blockers`, `alloc_spikes`,
`alloc_spike_programs`, `alloc_spike_families`, `alloc_ladders`, `alloc_ladder_rungs`,
`alloc_directives`, `alloc_directive_seats`, `alloc_actuations`, `alloc_price_runs`,
`alloc_price_cells`, `alloc_artifacts`, `alloc_notices`. Enumerations are SQL `CHECK`s that accept
exactly the named values (`run|pause|halt|stop`, `planned|submitted|sent|not_sent|uncertain|failed|skipped`,
`policy_committed|mail_delivered|mail_failed|applied|pending|superseded|not_applicable|failed`, …),
and no SQL in the schema or its readers uses `json_extract`.

### Who may write

`scripts/engine/alloc/store.py` is the only writer: the `Store` authorizer accepts an `alloc_*`
statement from the `alloc` module alone, so no script, App path or agent can reach a table directly.
Every mutation is a `BEGIN IMMEDIATE` transaction that carries its own witnesses: row `version` CAS
for CLI writers, the monotonic `ladders_revision` / `budget_revision` for ladder and budget edits, and
`expected_queue_version` / `expected_hold_id` (with `None` meaning "no active hold") for the loop.

### The standing directive command

`oc.sh room allocator directive commit "[ap:P]"` is the one command path for a standing allocator
steer: the `room allocator send` alias, `--lines` and raw `--close` replacement are retired.
`--message-file F` (or `-`) is optional: when `message_body is None` the writer composes the steer
in the same transaction from the committed directive and its seat rows (`compose_steer`), while an
explicit empty body still fails closed in `Mail.send`. Omitted `--lines-cap` and `--expect-version`
reach the writer as `UNSET`, never `None`: an omitted `--lines-cap` never clears `lines_cap`, and an
omitted `--expect-version` never CASes against `None`.

Ids are deterministic and hashed over caller input alone:
`directive_id = dir:<core>:<sha256(canonical_payload)[:12]>`,
`actuation_id = act:<directive_id>`, `message_key = alloc-dir:<directive_id>`, with `policy_extras`
taken exactly as supplied and never re-read from the store, so a retried identical command stays
idempotent and a deliberate `MailNotLive` fails closed (exit 75) with zero writes to any table. One
`Store.write(("alloc", "msg"))` transaction commits the directive, its seats, the actuation and the
Mail message, applying the policy change first inside it (`_apply_policy_in_tx` →
`alloc_program_policy`), so a committed steer and its effective policy never disagree.
`_preflight_conductor` runs before any store open, live or dry.

`--dry-run` is strictly read-only and zero-DDL: it executes before and outside `with _alloc_store(room)`,
never constructs `Allocator` (whose `__init__` creates schema), and previews policy, admission and
Mail liveness on read-only `Room.open()` after `Store.check_reader_floors()`. Policy set previews use the
same floor boundary. `oc.sh steer [ap:PROG] --allocator` is refused with exit 2,
closing the program-target route into the allocator, while `oc.sh steer --manager --allocator` remains
allowed for its inbox notices.

Private-branch code does not activate this route. After integration and the Manager's engine restart
with loaded-source ancestry readback, activation updates `[ap:51IP7G]` to this command, prunes the
`CAP0..CAP5` look rows and refreshes all program policies using each live `policy_version`, never a
hardcoded version.

### Reads

The allocator's seat kinds and blocks are registry projections, not local tables: `oc_allocator` resolves a ledger
seat role's solver kind through `oc_stamp.allocator_seat_kind` (the legacy alias, then a row's `ledger_seat_role`
reverse index, then the `row=` argument; `Manager` and `fork / forklift` stay unmapped, so neither enters a
seat-rate band), and `rules.role_block` reads `oc_stamp.allocator_block` for the seven design blocks, audit positions
included. Both read `config/stamp_rows.json` through `scripts/oc_stamp.py`, so a role's kind or block follows the
registry rather than a code edit.

## Inputs and outputs

| Component | Reads | Writes |
|---|---|---|
| `oc_posture` | usage ledger, logins, spend, typed queue, holds and spikes through Room | stdout only |
| `oc_allocator_queue` | typed queue and holds through Room | `alloc_*` through Allocator, then one-way mirrors |
| `oc_allocator_statements` / `oc_allocator_compile` | typed queue and ladders, program policy and tenures, `config/agents.toml` via `agent_catalog`, `config/allocator-providers.json` (`allocator-providers/2`: `subscription_families`, `providers`, `account_display_order`) | typed corrections through Allocator; no settings or statements authority file |
| `allocator_providers` | `config/allocator-providers.json` (`allocator-providers/2`; `rules.cash_routes` stays on the ladder problem, never this file) | nothing (per-process `@lru_cache`) |
| `oc_seat_posture` | posture output, typed ladders, `Room.allocator` | the chosen agent; no closure cache |
| `oc_allocator_loop` (when run) | typed statements, ledger, prices, Room execution | `alloc_*` through Allocator, registered artifacts and display mirrors |
| `oc_stamp` (the role-code registry) | `config/stamp_rows.json` (standard-library `json`, stat-keyed live reload) | nothing: read-only projections for every consumer above |

### Snapshot answers

`Room.allocator_*` answers every question from exactly one read-only WAL snapshot: `allocator_queue`,
`allocator_holds`, `allocator_spikes`, `allocator_ladders`, `allocator_directives`,
`allocator_actuations`, `allocator_price_runs`, `allocator_artifacts`, `allocator_notices`,
`allocator_loop_state` and `allocator_report`. `present_core` keeps `Room.allocator(P)` green across a
cutover window; `present_extended` fails closed with `CoverageError` (exit 5) rather than inventing an
empty answer. CLI queue/hold/directive/actuation projections and replay preserve the first error envelope
unchanged; text presentation formats errors without indexing policy-only fields. Breaking reader floors return
exit `75` in both JSON and text, never a fabricated empty list or `held: false`.
`allocator_artifacts` re-hashes every file it returns and refuses a mismatch.

### Keeper: quiet-system care

`Keeper.run_pass` calls `Allocator.reconcile_step` (a no-op until write admission) to release due `at`
holds, `sealed` holds whose blockers are all sealed and `resume` holds whose card resumed, advance
`pending → late → expired` spikes, settle steer actuations truthfully from the outbox
(`policy_committed → mail_delivered | mail_failed`, the latter keeping the policy enforced and raising
a `steer_mail_failed` notice) and clear sealed-program notices. A bounded `alloc:retention` slot runs
`Allocator.prune_step` (at most 50 rows per table per pass) and artifact file unlinking runs only in
the detached `oc.sh room allocator reclaim-artifacts`.

### Mirrors are one way

The queue page `[ap:153CP4]` and the seat-ladders page `[ap:UM3CSW]` are rendered from a committed
generation and pushed strictly after the transaction: a per-page `flock` outside SQLite re-reads the
latest WAL generation, stamps `mirror_generation`, releases the snapshot, and only then awaits the
Workflowy edit. A failed push returns `mirror_synced: false` and never rolls back SQLite; nothing
reads a mirror back except the one explicit `import-w6`. Export previews and pushes check reader floors before
domain SQL; `_push_mirrors` independently checks its fresh reader (or provided memory store) before opening
Workflowy, so a breaking floor is a stale refusal, not a mirror publication failure.

### External actuations in three witnessed phases

A live `start` or `login_switch` is never just a subprocess call. Phase 1 writes the intent
(`begin_external_actuation`) with the whole generation as its witnesses and the calling look's own
`proc_witness`. Phase 2 spawns the real child in its own session (`start_new_session=True`) and,
before waiting on it, commits the child's pid, its process-group id, start ticks and boot id
(`attach_external_child`). Phase 3 records the honest outcome (`finish_external_actuation`). A crash
anywhere in that window leaves `submission_state='submitted'`, which becomes `'uncertain'` on the next
look; `actuation resolve` refuses fail-closed while the owner or the child's whole process group is
alive, verifies a witnessed group dead (`child_dead_verified`) before unlocking, and demands the
explicit `--override-uncertainty` only when no child was ever witnessed.

### The look and its atomic checkpoint

`perform_look` captures one pre-`decide` snapshot of every generation it will witness, settles a
crashed look's own external actuations first, records the look's closures, then decides. Each acting
steer commits its directive revision, its normalized seat rungs, the policy change and the Mail
message in ONE literal `("alloc", "msg")` transaction, idempotency first on
`(directive_id, actuation_id, payload_sha256)`. The look's ledger, demand exposure, `last_look_id`,
`look_at`, login stands, the ChatGPT period edge, the typed notices and the registered artifacts then
commit LAST in one `commit_look_checkpoint`: the spend cursor moves only there, so a crash before it
re-scans `[watermark − SPEND_OVERLAP_SECONDS, now]` and charges a late-priced call exactly once.

### The cockpit reads one typed report

`oc_allocator_cockpit` renders `allocator_report/1` from `Room.allocator_report`, and reads its
attention, notes and recommendations from typed `alloc_notices` rows (`scope`, `code`, `severity`,
`headline`, `detail`) — never by reparsing prose. `why` and `what-if` read the same report plus the
look's own registered `look_snapshot` and `problem_input` artifacts, verifying each SHA-256. A missing
artifact is reported; a stale sibling file is never consulted.

### Typed keys across saved files

Prices use `(seat, ladder)` keys and forecast seat hours use `(seat, account)` keys in memory.
The existing `allocator_stability/frozen.py` codec owns their canonical JSON encoding and typed restoration;
solver, price and look readers delegate to it, rather than normalizing packed strings inside `build_problem`.
Tagged tuple keys and tag-leading ordinary strings remain distinct across a save/load round trip.

### Retired

`parse_steer`, the `actions.sqlite3` journal (`open_action_journal`, `ActionHistory`), steady-state
`state.json` / `statements.json` / `settings.json` authority, `.problem.json` sibling guessing,
pipe-packed solver keys, `"80%"` cap slicing, the `([hd])(\d+)` lookback regex and the cockpit's
`_attention` / `_note_lines` reparsers. Their data, where it still matters, arrives through the one
`import-w6` and never again.
