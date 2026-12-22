# Manager memory and the Desk

> Destination 2 guide reconciled against joined Unit 9 memory, `8a` (`F6`/`[ap:95BZJ7]`/`common-base-r19`), Unit 8, `J2` (`b9ab748e7`) and `sw1-b` code at `d2/part2 @ c0d11e6e1`.

The memory searches Dan's dated words and their evidence. It does not decide current program, session or message state; `oc.sh room` is that read path. The Manager has no memory-maintenance duty.

`oc_mem.py` and `scripts/memory/**` own the search/indexing work. Architecture: [memory](architecture/opc-memory.md), [event dates](architecture/opc-memory-time.md), [Desk flow](architecture/opc-desk.md) and [rulings](architecture/opc-desk-rulings.md). Contracts: Unit 9 [ap:NDZTU4], Unit 8 [ap:22G3A3], F6 [ap:HFMW0X], sw1-b [ap:WM6J6C] and Database Design [ap:CQBBJZ].

## Search and evidence

Use the absolute repository launcher with `mem search`, `show`, `walk`, `verify`, `status`, `ingest`, `embed`, `compact`, `prune` and the claims verbs. Put long questions in files:

```text
oc.sh mem search --question-file F --for decide --bar 1,2 --program "[ap:P]" --json
oc.sh mem search --question-file F --history
oc.sh mem show REF
oc.sh mem walk REF --to-level 1
oc.sh mem verify QUOTATION
oc.sh mem claims list
oc.sh mem status
```

`--history` removes recency weighting when asking what he said or decided before; it does not rewind the sources. `--event-since 14d` selects a lower event-date bound, not an as-of snapshot. Undated evidence stays labelled `date unknown`, not assigned a file date or epoch zero. `show`, related context and evidence edges remain current reads.

| Level | Evidence and owner |
|---|---|
| L1 | Dan's own recorded words and qualifying historical attribution, with exact source provenance. |
| L2 | The Manager's pages; Room supplies the program-root exclusion set and Manager seat identities. |
| L3 | Program pages, reports and agent-written context. |
| L4 | Dated claims in `claims.sqlite3`, authored only by the claim writer and projected to Git. |
| L5 | Desk rulings, fates and evidence through Room's Desk facade. |
| L6 | Dan's curated Anchor Docks. |

A claim, ruling or program page is a lead to his words, not his words. Quotation verification checks the exact span and its provenance. The Desk's permission and current Desk page, supplied to each run, own its decision bar.

Meaning search uses the configured Perplexity contextual space, with model, dimensions and encoding treated as one declared space. A failed embedder is named; keyword-only retrieval is an explicitly labelled degraded result. The standalone local space is not silently substituted. Ingest reports each level's failure independently so one level cannot prevent the others' ingest or prune.

## L1 provenance, not a speaker guess

New L1 admission reads fields written at the send: `author_kind`, `original_text` and `reply_segments_json`. Dan's App send has the admitted Dan-door provenance; only his original words, or Reply segments explicitly marked as his new words, are promoted. Refined prose and quoted agent context do not become his words.

Missing or partial segmentation is reported as `segmentation_not_recorded`. An input without that provenance is `author_not_recorded`, not Dan merely because the transport stored it as a user message. A relaying session's stamp remains that session's authored message.

Views may link a message to its native input through `engine_turn_id` and the admitted native-id relationship; a missing link stays unknown and never removes otherwise qualifying message evidence. Pre-C7 V4 attribution remains a read-only `archival-legacy` corpus. A model-classified note span is not newly promoted into L1.

`memory/manager_turns.py` reads reduced History from `archive.sqlite3` read-only, plus the newer live sources named by `Room.running_sessions` and their recorded transcript paths. Pure `claude_records` and `agy_records` decode content. There is no global transcript scan or live-state reading from History.

L2's program filtering uses `Room.programs` roots, never a title/tag classifier. L3 uses structural filenames for cards, roots and HTML reports; unassociated pages stay pages with unknown authorship rather than acquiring an inferred authority.

## The five-minute Desk flow

Routine program replies and bare `--manager` sends go to `role:inbox`; explicit `--manager desk` goes to `role:desk`. Both scheduled seats use `period_s = 300`. Direct `--manager primary` reaches `role:primary`. `oc.sh inbox_agent relay` transfers selected items with structured custody, not a prose batch code.

The `role:desk` holder dispatches; it does not rule the batch itself. `oc.sh desk run --from-messages …` starts a fresh `desk-run` session through U2-P5, with `desk_runs`, `desk_run_items`, M1 and the dispatcher's `covered:M1` ring. Direct or carried rings are wakes, not batch items.

The run uses:

- `oc.sh desk rule --run RUN --file F --deliver answer` for the ask's answer, or `--deliver to-manager` to transfer it upward; `to-program` and `recorded` remain the contract's other explicit routes.
- `oc.sh desk finish --run RUN` to finish ruled/escalated items, send the cards notice when applicable, and run foreground `desk explain --write-report` for rulings still missing `report_ap` (`oc.sh desk run-close RUN --reason timed_out|superseded` handles those runs the same way).
- `oc.sh desk relay --items M-‹n› --key K` and `Desk.record_fate` for explicit later custody/fate changes; finished runs are not reopened by a guessed reply.
- `oc.sh desk ask-proxy --run RUN --round-file F` for a Grill Me round, or `oc.sh desk ask-proxy --run RUN --collect` to collect it.

RUN, message numbers, K and the files above are the actual run, selected items, idempotency key and ruling or round inputs; choose the reason and delivery route for the real case.

The ruling and its message commit together in `("desk", "state")`. `CH-F6-1` (`X18`) is the single four-case answer-custody gate (minus its retired revision branch under `[ap:95BZJ7]`), and `desk_relays` records custody transfers across its six `transfer_kind` values (`inbox_relay`, `escalate`, `ruling_to_manager`, `ruling_to_program`, `primary_relay`, `primary_revision`). `Room.answers_for` pages the recorded chain beginning at `answer:‹root_id›`, following its `supersedes` links in one read snapshot. Revised ruling answers travel as superseding `steer` messages per `8a` CQ-2; delivery remains the message row's state.

Every managed write uses I-3's caller identity and in-transaction authority. The Desk may perform the Manager work its live permission grants, including `oc.sh backup decide` for a blocked delete. A ruling closing a session performs `oc.sh seat close ‹S›` and records its outcome before committing that ruling.

## Grill Me and explanation reports

`oc.sh desk ask-proxy --run RUN --round-file F` starts the stand-in on `agents/memory/proxy.md`, role `desk-grill`, through the dispatch act. Each round is a keyed ask, `grill:‹run›:‹round›`. The stand-in writes `oc.sh room answer M-‹n› --file F`; the Desk uses `oc.sh ring --on M-‹n›` and `Room.answers_for`, then keeps `grill: {used, proxy_session, rounds}` on the ruling. The `auto`, `required` and `off` program modes remain stored Desk facts.

`oc.sh desk explain DR-…` is read-only ruling lookup by default (`--again` alone starts nothing). `oc.sh desk explain DR-… --write-report` (or `--owed`, exhausting `Room.desk_explanations_active`) opts in to capture one page (`point.capture`, zero birth-kind metadata), record `report_ap` via `Desk.record_report_ap`, and start a `desk-explain` worker; `desk finish` and `desk run-close` run foreground `desk explain --write-report` for rulings still lacking `report_ap`, and the five-minute tick re-finds any ruling still without one. There is no separate explanation-lifecycle state or worker-claim table (`[ap:95BZJ7]`): `report_ap` (`NULL` vs set) is the sole progress fact. Existing pre-C7 report links stay read-only in `pre_c7_report` and are never reused.

## Claims, deadlines and closing

`oc-mem-ingest.timer` retains its 15-minute schedule. `oc-mem-claims.timer` checks hourly at :30 UTC, with one finished claims run per claims day and serialized starts. Its act-5 dispatch writes a rowed session and first input. Room's close facts and I-9 process answer distinguish a live run, a gone unfinished run and a finished run; OpenCode's idle turn is not session closure.

Dan's one-hour bounded-job cutoff closes an unfinished claims session and reports it to the primary; the next run starts from the newest **finished** run, with already-written claims in its inventory. `finished_at_ms` is written by the claim writer's finish act, not inferred from a digest or successor. The Desk's separate one-hour run cutoff is handled by `job:oc-lifecycle` through `oc_lifecycle.run_pass` and `oc_seat.stop_session`; its dispatcher closes the run and releases unfinished items according to their rows.

Launch and seating acts write O22 check-in deadlines; `oc.sh checkin [--until T]` refreshes them. They surface unfinished work without a quiet-time heuristic. The Manager's explicit response is `oc.sh seat close ‹S›` or `oc.sh room close ‹S›`.

Every handled input ends with `oc.sh card --‹kind› --covers M-‹n›`. A program lead uses `--waiting --covers M-‹n›` while the program continues; its `--done` declares the whole program finished, writes `programs.stance='done'` and emits `stop-done` to `role:inbox` even without `--close`. Non-lead claim writers, engine-daily sessions and finished run workers retain ordinary `--done` input coverage and use `--close`. Conditional quick auto-seal is described in [program-cards.md](program-cards.md). Rerun a refused or tool-timed-out stop; on `not known`, leave the report and end the turn. A ring records a later wake without a waiting shell.

## Stores, retention and Git

The search index is `~/.cache/opencode-companion/memory/index.sqlite3`, with sibling derived `vectors/`; its declared schema is checked at open. Group M backs up the index, including paid embeddings. Claims live in `claims.sqlite3`; run folders and writer requests live under the configured memory state directory. `config/memory.json` and its explicit user overlay provide settings.

Ingest/prune retain L1, L4 and L6 indefinitely, L2 and L5 for 730 days, L3 for 180 days. Aged document text, edges and vectors leave together, selected by source-recorded dates, never file mtime. Claims-run and note-record retention use their declared settings in `config/memory.json` (`claims_run_retention_days: 180`, `note_record_retention_days: 180`); missing dates are kept and reported. Source evidence remains in its owning History/Workflowy/Git store.

`mem compact` is the explicit index-conversion door, not an ingest-time migration. It preserves a checked copy and reports the result; embedding-space retirement and derived-matrix rebuilding remain explicit operations.

`MemoryWriter` commits its retained claim, horizon, seed and artifact requests under the exporter's shared writer lock; it does not write current Desk rulings or modes. Claims topic files and `horizon.md` are one-way renders of `claims.sqlite3`. Current Desk rulings, fates and modes live in `engine.sqlite3`; Room's Desk facade reads those facts. Existing Git ruling and `desk-modes.yaml` files remain historical records, not a second current writer. See [nexus-data](nexus-data.md).

For the veto, Tower, refusal and remediation doctrine, read its live owners: [ap:QBVKQP], [ap:3OYGGK], [ap:6EKDRI] §4.0 and [ap:3XGMY1] §6.

- **Pre-C7 retention keys (`config/memory.json`, `§16:207–208, :220`, Manager `DR-20261216-143`):** `retention_days` (`L2=730`, `L3=180`, `L5=730`; `L1/L4/L6=null`) and explicit integer horizons `claims_run_retention_days = 180` and `note_record_retention_days = 180` are configured (zero code default; when null, `oc.sh mem prune` drops nothing from `mem_claim_runs` or note classification records).
