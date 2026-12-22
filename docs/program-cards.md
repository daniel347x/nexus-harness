# Program cards and the stop verb

> Destination 2 guide reconciled against joined Unit 5, `G1` (`2d83ecb7f` `operations.program_archives`), Core, F5/F8, CH-W and `[ap:95BZJ7]` at `d2/part2 @ c0d11e6e1`.

The card is a readable account of a program, not its lifecycle oracle. `CardsStore` owns `prog_cards`, `prog_owed` and its owner rows; `ReportsStore` owns reports and report links. Every reader asks Room. `program_cards.py` renders those facts to the card page in one direction; neither a hand-edited note nor a local JSON projection is imported as truth.

The one card schema has no per-card quick/full discriminator. The program's kind, lifecycle, pause and stance come from `Room.program` and its declared writers. Architecture: [opc-cards-reports](architecture/opc-cards-reports.md). The contracts are Unit 5 [ap:98SM36] and Database Design [ap:CQBBJZ].

## Stop after handling an input

Every session ends a handled input through the same stop door, but the outcome depends on the caller's actual seat hold.
A program lead uses `--waiting --covers M-‹n›` while the program continues. Use `--done` only when the whole program
is finished: a held lead's stop writes `programs.stance='done'` and emits a `stop-done` notice to `role:inbox`,
even without `--close`. Non-lead workers retain ordinary `--done` input coverage and their normal finished-worker closes.

```text
oc.sh card --waiting --covers M-‹n›
# --done declares program completion for a lead; ordinary input completion for a non-lead worker
oc.sh card --done --covers M-‹n›
oc.sh card --partial --covers M-‹n›
oc.sh card --failed --covers M-‹n›
oc.sh card --halted --covers M-‹n›
oc.sh card --handoff --covers M-‹n›
oc.sh card --done --covers M-‹n› --close
```

Run through `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh`. The caller is I-3's session identity, checked inside I-7's transaction; no writer label substitutes for it. `--covers` names the delivered input, not the result page. The stop waits for the input's committed delivery, advances coverage, records the outcome and, for the program's lead, its stance. A finishing stop replaces the caller's own `--waiting` on the same input, because a background command can wake a waiting session with no new input to cover. Any other repeat of an already-covered input is a total no-op, and the text line then names the stop that is still recorded.

`--close` requests the caller's own close; job-started one-shot sessions and finished counted workers use it. The engine stop follows the commit, with the caller stopped last where the act returns a cohort. A close request is a stored act, not an inference that the OS process has ended.

**Quick completion:** a held lead's `--done` auto-seals an open, unpaused quick program with no Keep mark.
A paused or kept quick program does not auto-seal through this predicate; its lead's `--done` still declares the
whole program finished and emits the notice. The same seal hooks run as the explicit seal. Neither waiting rings,
omitting `--close`, the last chat line nor a Result heading changes the meaning of the lead's `--done`.

Rerun a refused or tool-timed-out stop. On a `not known` refusal, preserve the Result and end the turn. A launch/seating act wrote the initial O22 deadline; `oc.sh checkin [--until T]` is the sole explicit supervision deadline setter and sole `last_checkin_at` writer (`card --waiting --until T` sets program `stance_until` only, never a supervision deadline). For a deliberately planned wait, run `oc.sh checkin --until T` before `oc.sh card --waiting --covers M-‹n›`: X5 preserves any live waiting deadline across all applicable non-primary callers (workers, helpers, Conductors, and standing Inbox/Allocator/Desk holders; `role:primary` remains exempt). Worker and helper overdue reports route through the existing shared supervisor router (parent or current program Conductor seat, with existing fallback), re-arm still-owed subjects at supervisor report coverage or recipient close, and use finite F5 startup adoption for quiet handled report sets; the Manager's explicit close remains `oc.sh seat close ‹S›` or `oc.sh room close ‹S›`. `oc.sh ring --on M-‹n›` and `--at T` record later wakes without keeping a shell running and never write deadlines.

## Write the account, not a state mirror

Text and Owed writes still use `oc.sh card "[ap:P]"`:

```text
oc.sh card "[ap:P]" --purpose-file F
oc.sh card "[ap:P]" --progress-file F
oc.sh card "[ap:P]" --result-file F --done --report "[ap:ID]"
oc.sh card "[ap:P]" --result-file F --done --no-report-file WHY
oc.sh card "[ap:P]" --owed-json-file F
oc.sh card "[ap:P]" --owed-item-file F --owed-owners OWNERS
oc.sh card "[ap:P]" --owed-close ID
oc.sh card "[ap:P]" --owed none
oc.sh card "[ap:P]" --show --json
```

Purpose says why the program exists; Progress is the lead's authored estimate; Result says what came out and what it means. They do not set session liveness. A halt's `--pin` uses the loud pin act for pages that will still be written. A completed authored page is frozen explicitly by its writer; a refused freeze is reported, not hidden.

Owed is typed: stable item id, text, state, owners, action kind, urgency and optional source/version. Omitting it leaves items alone; `--owed-close` completes a named item; `--owed none` withdraws the open set. Supply the actual comma-separated owners as OWNERS, or in each structured JSON item; do not treat the CLI's default `dan` as an ownership decision. Owner strings are fields, never parsed from a prose `Dan:` prefix. The Owed actors vocabulary is `config/actors.toml`, loaded by `scripts/actors_vocab.py`.

The note shows Purpose, Progress, Result, Seal request, Reports and Owed as applicable. A request to seal is passive card content, not a work queue or Dan's automatic obligation. New script-created card nodes use the AP-id and tag parameters. Card discovery is by the stored handle, not a child-title or tag scan.

`ProgramCards.sync` reads Room and writes the module's own whole card rendering. It takes no new seat hold and does not parse the note back. A failed mirror leaves the committed facts intact and reports the failure; the next explicit sync can publish them.

## Pause, seal, reopen and promote

- `oc.sh pause "[ap:P]" --until T` or `--forever` records the pause; `--clear` removes it. The card refresh shows it. The program root is not a second pause display.
- `oc.sh seal "[ap:P]"` calls the one seal act, then `oc_seal.finish` on exactly the cohort that transaction returned. It records lifecycle, returns waiting messages, ends the program's seat hold and requests closes; it does not scan sessions again after commit.
- The X7 seal hook removes the allocator queue entry and lifts the program's holds in the admitted transaction. F8 X7 clears `operations.program_waits` strictly when the sealing caller holds `role:primary` or is an attested `app:*` actor; F8 X5 does not delete `operations.program_waits` (preserving Dan's wait-on mark across lead done-stops and quick-lead auto-seals until `role:primary` clears it or primary/App seals the program).
- `oc.sh room reopen "[ap:P]"` is the primary's reopen act (calling `X12`'s purge fence; it makes no archive check, while archiving refuses any program that is still open under `[ap:95BZJ7]` — an archived quick program's follow-up is a new quick program citing it).
- `oc.sh promote "[ap:P]"` changes quick to full through the owning act, without replacing its card.

Workflowy archiving is the daily archive owner's work after retention, not a foreground seal child: `oc.sh archive_sealed "[ap:P]"` publishes the verified archive fact to `operations.program_archives` (`basis='confirmed_delete'`), and `oc.sh archive_sealed "[ap:P]" --record-receipt FILE [--apply]` records `basis='operator_observed'` for an existing verified export file (`G1`). Developer-root cleanup uses Unit 7's recorded `dev_roots`, not a seal-time prose list. App Seal/Reopen admission belongs to the separate F4 door contract; this guide does not choose it.

## Reports

`oc.sh html open` and `oc.sh html land` remain the report doors. Each writes through `ReportsStore` under I-3, then synchronizes the card from `Room.reports`; the report act does not write a second card record. Its artifact folder and address are explained in [nexus-data](nexus-data.md).

Result text may name `--report "[ap:ID]"` or give `--no-report-file F`; the existing report rule applies without a new confirmation ritual. A report's page, file commit, stored landing and card projection are distinct facts.

## Read and inspect

Use `oc.sh room cards`, `oc.sh room card get "[ap:P]"`, `oc.sh room reports list` and `oc.sh room program "[ap:P]"` for their respective facts. The kept `oc.sh view --wait` observes Boom's own run through Room; it is not a session-completion substitute.

`oc.sh records_check` checks YAML syntax on caller-named pages only. It never repairs or judges managed state. Source publication is `oc.sh source status --json`. Workflowy-authored continuation, Ledger and Result pages remain the program's data plane.

The veto, Tower, refusal and remediation doctrine is carried by its live pages, not restated here: [ap:QBVKQP], [ap:3OYGGK], [ap:6EKDRI] §4.0 and [ap:3XGMY1] §6.
